#!/usr/bin/env python3
"""Security and routing regression tests for container-host provisioning.

The test is deliberately host-independent: Docker inspection and privileged
commands are represented by exact in-memory responses, while filesystem and
Unix-socket checks use a disposable tree.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import platform
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


HERE = Path(__file__).resolve().parent



ZELLO_FIXTURE = '''import os\nimport json\nimport time\n\ndef _ke7wil_clean_talker_name(user):\n    return str(user or "")\n\ndef _ke7wil_zello_is_banned(user):\n    return False\n\n# KE7WIL safe Zello stream debug export\n\nasync def stream_start(self, user):\n    if _ke7wil_zello_is_banned(user):\n        pass\n\nasync def stream_stop(self, user):\n                                            self._zello_ptt.clear()\n                                            # Drop any decoded PCM left from the completed Zello transmission.\n    pass\n\nasync def binary(self):\n    if _ke7wil_zello_is_banned(self._talk_user):\n        pass\n'''

def load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def rejected(call, *args, **kwargs) -> None:
    try:
        call(*args, **kwargs)
    except (RuntimeError, SystemExit, TypeError, ValueError):
        return
    raise AssertionError(f"unsafe input was accepted by {call.__name__}")


def test_detection(detect) -> None:
    with tempfile.TemporaryDirectory(prefix="asr-detect-") as temporary:
        root = Path(temporary)
        assert detect.detect(root)["backend"] == "unsupported"

        (root / "etc/asterisk").mkdir(parents=True)
        (root / "etc/asterisk/rpt.conf").write_text("[nodes]\n")
        (root / "run/systemd/system").mkdir(parents=True)
        (root / "usr/sbin").mkdir(parents=True)
        (root / "usr/sbin/asterisk").write_text("")
        result = detect.detect(root)
        assert result["supported"] is True and result["backend"] == "native-asl3"

        (root / ".dockerenv").touch()
        result = detect.detect(root)
        assert result["supported"] is False and result["backend"] == "unsupported"
        broker = root / "run/allscan-reimagined-host/bridge-setup.sock"
        broker.parent.mkdir(parents=True, exist_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(broker))
            result = detect.detect(root)
            assert result["supported"] is True and result["backend"] == "container-client"
        finally:
            listener.close()

    with tempfile.TemporaryDirectory(prefix="asr-cgroup-") as temporary:
        root = Path(temporary)
        (root / "proc/1").mkdir(parents=True)
        (root / "proc/1/cgroup").write_text("0::/docker/deadbeef\n")
        assert detect.in_container(root)


def profile_value(ast: Path, asr: Path, proc: Path, runtime: Path | None = None, **changes):
    value = {
        "schema": 1,
        "backend": "container-host",
        "webContainer": "layered-allscan",
        "asteriskContainer": "allstarlink3",
        "asteriskConfig": str(ast),
        "asrConfig": str(asr),
        "clientUid": 33,
        "clientGid": 33,
        "hostProc": str(proc),
        "runtimeHostRoot": str(runtime or (ast.parent / "runtime")),
    }
    value.update(changes)
    return value


def test_profile_and_mapping(backend) -> None:
    with tempfile.TemporaryDirectory(prefix="asr-profile-") as temporary:
        root = Path(temporary)
        ast, asr, proc, runtime = root / "asterisk", root / "asr", root / "proc", root / "runtime"
        ast.mkdir(); asr.mkdir(); runtime.mkdir(); (proc / "self").mkdir(parents=True)
        (proc / "self/status").write_text("Name:\tself\n")
        profile = backend.ContainerProfile.parse(profile_value(ast, asr, proc))
        assert profile.asterisk_config == ast.resolve()
        assert profile.asr_config == asr.resolve()

        original = backend.load_profile
        backend.load_profile = lambda path=None: profile
        try:
            assert backend.map_path(Path("/"), "/etc/asterisk/rpt.conf") == ast / "rpt.conf"
            assert backend.map_path(Path("/"), "/etc/allscan-reimagined/bridges.json") == asr / "bridges.json"
            assert backend.map_path(root, "/etc/asterisk/rpt.conf") == root / "etc/asterisk/rpt.conf"
            rejected(backend.map_path, Path("/"), "/etc/asterisk/../shadow")
            rejected(backend.map_path, Path("/"), "etc/asterisk/rpt.conf")
            outside = root / "outside"; outside.mkdir()
            (ast / "redirect").symlink_to(outside, target_is_directory=True)
            rejected(backend.map_path, Path("/"), "/etc/asterisk/redirect/owned.conf")
        finally:
            backend.load_profile = original

        bad = [
            {"schema": 2}, {"backend": "native"},
            {"asteriskContainer": "allstarlink3;id"},
            {"asteriskContainer": "../allstarlink3"},
            {"asteriskConfig": "relative/path"},
            {"asteriskConfig": str(ast / ".." / "escape")},
            {"asrConfig": str(ast)}, {"clientUid": 0}, {"clientUid": 65536},
            {"clientGid": 0}, {"clientGid": 65536}, {"clientGid": "33"},
            {"clientUid": "33"}, {"hostProc": "proc"},
            {"runtimeHostRoot": "runtime"}, {"runtimeHostRoot": "/"},
        ]
        for change in bad:
            rejected(backend.ContainerProfile.parse, profile_value(ast, asr, proc, **change))
        extra = profile_value(ast, asr, proc); extra["unexpected"] = True
        rejected(backend.ContainerProfile.parse, extra)

        link = root / "asterisk-link"
        link.symlink_to(ast, target_is_directory=True)
        rejected(backend.ContainerProfile.parse, profile_value(link, asr, proc))
        missing = root / "missing"
        rejected(backend.ContainerProfile.parse, profile_value(missing, asr, proc))
        rejected(backend.mounted_source, {"Mounts": [{
            "Destination": "/etc/asterisk", "Source": "/",
            "RW": True, "Type": "bind",
        }]}, "/etc/asterisk")

        # An unprivileged process cannot create the root-owned immutable profile
        # required by load_profile; it must fail closed rather than trusting it.
        profile_path = root / "profile.json"
        profile_path.write_text(json.dumps(profile_value(ast, asr, proc)))
        if profile_path.stat().st_uid != 0:
            rejected(backend.load_profile, profile_path)


def test_discovery(backend) -> None:
    with tempfile.TemporaryDirectory(prefix="asr-discover-") as temporary:
        root = Path(temporary)
        ast, asr, proc, runtime = root / "asterisk", root / "asr", root / "proc", root / "runtime"
        ast.mkdir(); asr.mkdir(); runtime.mkdir(); (proc / "self").mkdir(parents=True)
        (ast / "rpt.conf").write_text("[nodes]\n")
        (ast / "modules.conf").write_text("[modules]\n")
        (asr / "config.json").write_text('{"node":"641890","bridges":[]}\n')
        (proc / "self/status").write_text("ok\n")
        (ast / "rpt.conf").write_text("[nodes]\n")
        (ast / "modules.conf").write_text("[modules]\n")
        (asr / "config.json").write_text("{\"bridges\":[]}\n")

        def row(destination: str, source: Path, *, running=True, rw=True):
            return {"State": {"Running": running}, "Mounts": [{
                "Destination": destination, "Source": str(source),
                "RW": rw, "Type": "bind",
            }]}

        rows = {"web": row("/etc/allscan-reimagined", asr),
                "asterisk": row("/etc/asterisk", ast)}

        def runner(argv, **_kwargs):
            if argv[1] == "exec":
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, json.dumps([rows[argv[-1]]]), "")

        profile = backend.discover("web", "asterisk", runner, client_uid=33,
                                   client_gid=33, host_proc=proc, runtime_host_root=runtime)
        assert profile.asterisk_config == ast.resolve()
        assert profile.asr_config == asr.resolve()
        assert profile.asterisk_container == "asterisk"
        rejected(backend.discover, "same", "same", runner, client_uid=33,
                 client_gid=33, host_proc=proc, runtime_host_root=runtime)
        rejected(backend.discover, "web;id", "asterisk", runner, client_uid=33,
                 client_gid=33, host_proc=proc, runtime_host_root=runtime)

        rows["asterisk"] = row("/etc/asterisk", ast, running=False)
        rejected(backend.discover, "web", "asterisk", runner, client_uid=33,
                 client_gid=33, host_proc=proc, runtime_host_root=runtime)
        rows["asterisk"] = row("/etc/asterisk", ast, rw=False)
        rejected(backend.discover, "web", "asterisk", runner, client_uid=33,
                 client_gid=33, host_proc=proc, runtime_host_root=runtime)
        rows["asterisk"] = row("/etc/asterisk", ast)
        rows["web"] = row("/etc/allscan-reimagined", ast)
        rejected(backend.discover, "web", "asterisk", runner, client_uid=33,
                 client_gid=33, host_proc=proc, runtime_host_root=runtime)
        rows["web"] = row("/etc/allscan-reimagined", asr)

        def ambiguous(argv, **_kwargs):
            return subprocess.CompletedProcess(argv, 0, "[]", "")
        rejected(backend.discover, "web", "asterisk", ambiguous, client_uid=33,
                 client_gid=33, host_proc=proc, runtime_host_root=runtime)

        def broken(argv, **_kwargs):
            return subprocess.CompletedProcess(argv, 1, "", "denied")
        rejected(backend.discover, "web", "asterisk", broken, client_uid=33,
                 client_gid=33, host_proc=proc, runtime_host_root=runtime)


def test_active_profile(backend) -> None:
    with tempfile.TemporaryDirectory(prefix="asr-active-") as temporary:
        root = Path(temporary)
        ast, asr, proc, runtime = root / "asterisk", root / "asr", root / "proc", root / "runtime"
        ast.mkdir(); asr.mkdir(); runtime.mkdir(); (proc / "self").mkdir(parents=True)
        (ast / "rpt.conf").write_text("[nodes]\n")
        (ast / "modules.conf").write_text("[modules]\n")
        (asr / "config.json").write_text('{"node":"641890","bridges":[]}\n')
        (proc / "self/status").write_text("ok\n")
        profile = backend.ContainerProfile.parse(profile_value(
            ast, asr, proc, runtime, webContainer="web", asteriskContainer="asterisk"))
        rows = {
            "asterisk": {"State": {"Running": True}, "Mounts": [{
                "Destination": "/etc/asterisk", "Source": str(ast), "RW": True, "Type": "bind"}]},
            "web": {"State": {"Running": True}, "Mounts": [{
                "Destination": "/etc/allscan-reimagined", "Source": str(asr), "RW": True, "Type": "bind"}]},
        }

        def runner(argv, **_kwargs):
            if argv[1] == "exec":
                return subprocess.CompletedProcess(argv, 0, "", "")
            if argv[1] == "ps":
                return subprocess.CompletedProcess(argv, 0, "web\n", "")
            if argv[1] == "exec":
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, json.dumps([rows[argv[-1]]]), "")

        backend.validate_active_profile(profile, runner)
        rows["asterisk"]["State"]["Running"] = False
        rejected(backend.validate_active_profile, profile, runner)
        rows["asterisk"]["State"]["Running"] = True

        def duplicate(argv, **_kwargs):
            if argv[1] == "exec":
                return subprocess.CompletedProcess(argv, 0, "", "")
            if argv[1] == "ps":
                return subprocess.CompletedProcess(argv, 0, "web\nweb2\n", "")
            if argv[1] == "exec":
                return subprocess.CompletedProcess(argv, 0, "", "")
            name = "web" if argv[-1] == "web2" else argv[-1]
            return subprocess.CompletedProcess(argv, 0, json.dumps([rows[name]]), "")
        rejected(backend.validate_active_profile, profile, duplicate)

        def missing(argv, **_kwargs):
            if argv[1] == "exec":
                return subprocess.CompletedProcess(argv, 0, "", "")
            if argv[1] == "ps":
                return subprocess.CompletedProcess(argv, 0, "", "")
            if argv[1] == "exec":
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, json.dumps([rows[argv[-1]]]), "")
        rejected(backend.validate_active_profile, profile, missing)


def test_read_profile_snapshot(backend, adapter) -> None:
    """CI budget: two Docker inventory commands, one fresh module probe per read."""
    import copy
    with tempfile.TemporaryDirectory(prefix="asr-read-profile-") as temporary:
        root = Path(temporary)
        ast, asr, proc, runtime = root / "asterisk", root / "asr", root / "proc", root / "runtime"
        ast.mkdir(); asr.mkdir(); runtime.mkdir(); (proc / "self").mkdir(parents=True)
        (ast / "rpt.conf").write_text("[nodes]")
        (ast / "modules.conf").write_text("[modules]")
        (asr / "config.json").write_text('{"node":"641890","bridges":[]}')
        (proc / "self/status").write_text("ok")
        profile = backend.ContainerProfile.parse(profile_value(
            ast, asr, proc, runtime, webContainer="web", asteriskContainer="asterisk"))
        def row(name, ident, dest=None, source=None):
            return {"Name": "/" + name, "Id": ident * 64, "State": {"Running": True},
                    "Mounts": [{"Destination": dest, "Source": str(source), "RW": True, "Type": "bind"}] if dest else []}
        baseline = [row("web", "a", "/etc/allscan-reimagined", asr),
                    row("asterisk", "b", "/etc/asterisk", ast), row("other", "c")]
        # Extra running containers must not increase the subprocess count.
        baseline += [row("other" + str(i), format(i + 16, "02x") * 32)
                     for i in range(20)]
        for item in baseline[3:]:
            item["Id"] = item["Id"][:64]
        inventory = "".join(item["Id"] + " " + item["Name"][1:] + "\n" for item in baseline)
        calls = []
        def check(rows=None, listing=inventory, inspect_rc=0, probe_rc=0, ps_rc=0):
            def runner(argv, **kwargs):
                calls.append(argv)
                if argv[1] == "ps":
                    return subprocess.CompletedProcess(argv, ps_rc, listing, "")
                if argv[1] == "inspect":
                    assert argv[2:4] == ["--type", "container"]
                    return subprocess.CompletedProcess(argv, inspect_rc, json.dumps(rows if rows is not None else baseline), "")
                assert argv[1:3] == ["exec", "b" * 64]
                return subprocess.CompletedProcess(argv, probe_rc, "", "")
            return runner
        assert backend.validate_read_profile(profile, check()) == "b" * 64
        assert [c[1] for c in calls] == ["ps", "inspect", "exec"]
        assert len(calls[1][4:]) == len(baseline)
        calls.clear()
        assert backend.validate_read_profile(profile, check(list(reversed(baseline)))) == "b" * 64
        assert len(calls) == 3  # No cross-request cache.
        for change in (
            lambda rows: rows.pop(),
            lambda rows: rows.append(copy.deepcopy(rows[0])),
            lambda rows: rows[1].update(Id="d" * 64),
            lambda rows: rows[1].update(Name="/replacement"),
            lambda rows: rows[0]["State"].update(Running=False),
            lambda rows: rows[0]["Mounts"][0].update(Source=str(ast)),
            lambda rows: rows[1]["Mounts"].clear(),
            lambda rows: rows[1]["Mounts"].append(copy.deepcopy(rows[1]["Mounts"][0])),
            lambda rows: rows[2]["Mounts"].append(copy.deepcopy(rows[0]["Mounts"][0])),
            lambda rows: rows[2].update(Mounts=None),
        ):
            rows = copy.deepcopy(baseline)
            change(rows)
            rejected(backend.validate_read_profile, profile, check(rows))
        for runner in (check(inspect_rc=1), check(probe_rc=1), check(ps_rc=1),
                       check(listing=""), check(listing=inventory + inventory),
                       check(listing=inventory + "invalid\n")):
            rejected(backend.validate_read_profile, profile, runner)
        (ast / "modules.conf").unlink()
        rejected(backend.validate_read_profile, profile, check())

        # Verify routing, fresh authorization, and that only read-only commands
        # use the pinned-ID fast path; mutation retains the original validator.
        original = adapter.backend, adapter.authorize_command, adapter.subprocess.run
        events = []
        selected = SimpleNamespace(asterisk_container="asterisk")
        def run(argv, **kwargs):
            events.append(("exec", argv[2]))
            return subprocess.CompletedProcess(argv, 0, "", "")
        try:
            def read(_profile, runner):
                assert runner is run  # fresh inventory goes through the Engine API runner
                events.append("read")
                return "b" * 64
            def cli(*args, **kwargs):
                raise AssertionError("broker exec must use the Engine API runner")
            adapter.backend = lambda: SimpleNamespace(
                load_profile=lambda: selected, docker_engine_run=run,
                validate_read_profile=read,
                validate_active_profile=lambda _: events.append("mutation"))
            adapter.authorize_command = lambda *args, **kwargs: events.append("auth")
            adapter.subprocess.run = cli
            adapter.run_host("rpt lstats 641890")
            assert events == ["read", "auth", ("exec", "b" * 64)]
            events.clear()
            adapter.run_host("rpt cmd 641890 ilink 3 1999")
            assert events == ["mutation", "auth", ("exec", "asterisk")]
            events.clear()
            def deny(*args, **kwargs):
                raise RuntimeError("denied")
            adapter.authorize_command = deny
            rejected(adapter.run_host, "rpt stats 641890")
            assert events == ["read"]
        finally:
            adapter.backend, adapter.authorize_command, adapter.subprocess.run = original


def request(broker, value):
    return broker.read_request(io.BytesIO(json.dumps(value).encode()))


def test_broker(broker) -> None:
    setup = request(broker, {"schema": 1, "command": "dmr-plan", "payload": {"bridgeId": "qa_dmr"}})
    assert setup["kind"] == "setup"
    unified_setup = request(broker, {"schema": 1, "command": "net-bridge-plan", "payload": {"modes": {}}})
    assert unified_setup["kind"] == "setup"
    unified_reset = request(broker, {
        "schema": 1, "command": "net-bridge-reset",
        "payload": {"confirmation": "RESET NET BRIDGE"},
    })
    assert unified_reset["kind"] == "setup"
    update = request(broker, {"schema": 1, "update": "queue"})
    assert update["kind"] == "update"
    update_status = request(broker, {"schema": 1, "update": "status",
                                     "jobId": "20261124-120000-aabbccdd"})
    assert update_status["kind"] == "update"
    profile = SimpleNamespace(web_container="web", asterisk_container="asterisk", runtime_host_root=Path("/runtime"))
    environment = broker.child_environment(Path("/profile.json"), profile)
    assert environment["HOME"] == "/var/cache/allscan-reimagined/docker-home"
    assert environment["DOCKER_CONFIG"] == "/var/cache/allscan-reimagined/docker-config"
    assert environment["BUILDX_CONFIG"] == "/var/cache/allscan-reimagined/buildx"
    assert "/root" not in "\n".join(environment.values())
    valid_controls = (
        ("asterisk-read", ["-rx", "rpt lstats 641890"]),
        ("service-status", ["show", "ysfgateway-ysf_1002.service", "--no-pager", "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestampMonotonic"]),
        ("managed-dmr", ["--bridge", "qa_dmr", "--connect", "11111"]),
        ("managed-dmr", ["--bridge", "qa_dmr", "--disconnect"]),
        ("ysf", ["--connect", "qa_ysf", "12345", "--user", "N0CALL"]),
        ("ysf", ["--import-hosts", "qa_ysf"]),
        ("p25", ["connect", "qa_p25", "10200", "--user", "N0CALL"]),
        ("nxdn", ["status", "qa_nxdn"]),
        ("m17", ["--bridge", "qa_m17", "--user", "N0CALL", "connect", "--reflector", "M17-M17", "--module", "C"]),
        ("m17", ["catalog"]),
        ("m17", ["--bridge", "qa_m17", "qualification-start"]),
        ("m17", ["--bridge", "qa_m17", "qualification-complete"]),
        ("m17", ["--bridge", "qa_m17", "qualification-cancel"]),
        ("net-mode", ["--mode", "dmr"]),
        ("standard-link", ["--manual-link", "disconnect", "qa_p25"]),
        ("standard-link", ["--manual-link", "connect", "qa_m17"]),
        ("standard-link", ["--plan-json"]),
    )
    for program, args in valid_controls:
        if program == "ysf" and args[0] == "--import-hosts":
            continue
        result = request(broker, {"schema": 1, "program": program, "args": args})
        assert result["kind"] == "control"
    imported = request(broker, {
        "schema": 1, "program": "ysf", "args": ["--import-hosts", "qa_ysf"],
        "stdinBase64": "MTIzNDU7VVMtVEVTVDtUZXN0O2V4YW1wbGUubmV0OzQyMDAwOzAwMDtcblxu",
    })
    assert imported["kind"] == "control" and imported["controlStdin"].startswith(b"12345;")

    installer_source = (HERE / "asr-container-host-install.py").read_text(encoding="utf-8")
    assert "--proc-root {profile.host_proc} --user {SERVICE_USER}" in installer_source
    assert "It immediately setuid/setgid drops to" in installer_source
    broker_source = (HERE / "asr-container-host-broker.py").read_text(encoding="utf-8")
    assert 'request["program"] in {"p25", "nxdn"}' in broker_source
    assert '"--proc-root", str(profile.host_proc)' in broker_source
    assert 'environment["ASR_CONTAINER_WATCH_CONFIG"]' in broker_source
    # YSF catalog uploads arrive as bytes. Keep subprocess in binary mode for
    # that path, then normalize its output before building the JSON response.
    assert "text_mode = isinstance(input_data, str)" in broker_source
    assert "text=text_mode" in broker_source
    assert 'result.stdout.decode("utf-8", "replace")' in broker_source
    assert 'result.stderr.decode("utf-8", "replace")' in broker_source

    layered_source = (HERE.parent / "docker/layered-reapply.sh").read_text(encoding="utf-8")
    assert "asr-container-host-control-client.py" in layered_source
    assert "/usr/local/libexec/allscan-reimagined/asr-container-host-control-client.py" in layered_source
    assert "asr-container-update-client.py" in layered_source
    assert "allscan-reimagined-updater --queue-update" in layered_source
    assert "allscan-reimagined-ysf-bridge-control" in layered_source
    assert "allscan-reimagined-service-status" in layered_source
    reapply_source = (HERE / "asr-reapply.sh").read_text(encoding="utf-8")
    assert "allscan-reimagined-ysf-bridge-control --import-hosts" in reapply_source
    assert "allscan-reimagined-ysf-bridge-control --catalog-status" in reapply_source

    malformed = [
        None, [], {"schema": 1},
        {"schema": 2, "command": "dmr-plan", "payload": {}},
        {"schema": 1, "command": "../../bin/sh", "payload": {}},
        {"schema": 1, "command": "dmr-plan", "payload": []},
        {"schema": 1, "command": "dmr-plan", "payload": {}, "extra": True},
        {"schema": 1, "program": "../../bin/sh", "args": []},
        {"schema": 1, "program": "managed-dmr", "args": "--status"},
        {"schema": 1, "update": "shell"},
        {"schema": 1, "update": "status"},
        {"schema": 1, "update": "queue", "jobId": "20261124-120000-aabbccdd"},
        {"schema": 1, "update": "status", "jobId": "../../etc/passwd"},
    ]
    for value in malformed:
        rejected(request, broker, value)
    rejected(broker.read_request, io.BytesIO(b"{"))
    rejected(broker.read_request, io.BytesIO(b"x" * (broker.MAX_REQUEST + 1)))
    for program, args in (
        ("asterisk-read", ["-rx", "rpt lstats 641890; id"]),
        ("standard-link", ["--manual-link", "disconnect", "../qa"]),
        ("standard-link", ["--manual-link", "disconnect", "qa;id"]),
        ("standard-link", ["--manual-link", "restart", "qa_p25"]),
        ("standard-link", ["--manual-link", "connect", "qa_p25", "--config", "/tmp/file"]),
        ("standard-link", ["--once"]),
        ("standard-link", ["--plan-json", "--rpt-config", "/tmp/file"]),
        ("asterisk-read", ["-rx", "echolink show nodes"]),
        ("asterisk-read", ["-rx", "echolink show nodes; id"]),
        ("managed-dmr", ["--bridge", "qa_dmr;id", "--status"]),
        ("service-status", ["show", "docker.service", "--no-pager", "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestampMonotonic"]),
        ("managed-dmr", ["--bridge", "qa_dmr", "--connect", "11111;id"]),
        ("managed-dmr", ["--bridge", "qa_dmr", "--connect", "4000"]),
        ("managed-dmr", ["--bridge", "qa_dmr", "--connect", "16777216"]),
        ("managed-dmr", ["--bridge", "qa_dmr", "--status\n/bin/id"]),
        ("ysf", ["--connect", "../qa", "12345", "--user", "N0CALL"]),
        ("p25", ["connect", "qa_p25", "1", "--user", "$(id)"]),
        ("p25", ["connect", "qa_p25", "9999", "--user", "N0CALL"]),
        ("p25", ["connect", "qa_p25", "65535", "--user", "N0CALL"]),
        ("nxdn", ["connect", "qa_nxdn", "10", "--user", "N0CALL"]),
        ("nxdn", ["disconnect", "QA", "--user", "N0CALL"]),
        ("m17", ["--bridge", "qa_m17", "--user", "N0CALL", "connect", "--reflector", "M17-ABC;id", "--module", "A"]),
    ):
        rejected(broker.validate_control, program, args)

    units = ["asr-dmr-vocoder-qa_dmr.service", "asr-dmr-admin-qa_dmr.service"]
    assert request(broker, {"schema": 1, "program": "service-status",
                            "args": ["show-batch", *units]})["kind"] == "control"
    for args in (["show-batch"], ["show-batch", units[0]],
                 ["show-batch", units[0], units[0]],
                 ["show-batch", units[0], "docker.service"],
                 ["show-batch", units[0], "--all"],
                 ["show-batch", *[f"asr-mqtt-qa_{i}.service" for i in range(9)]]):
        rejected(broker.validate_control, "service-status", args)

    original_backend, original_peer, original_helper = broker.load_backend, broker.peer_uid, broker.HELPER
    with tempfile.TemporaryDirectory(prefix="asr-broker-") as temporary:
        helper = Path(temporary) / "helper"
        helper.write_text("#!/bin/sh\nexit 0\n"); helper.chmod(0o755)
        broker.HELPER = helper
        broker.load_backend = lambda: SimpleNamespace(
            load_profile=lambda _path: SimpleNamespace(
                client_uid=33, asterisk_container="asterisk", runtime_host_root=Path(temporary)),
            validate_active_profile=lambda _profile: None,
        )
        broker.peer_uid = lambda: 34
        try:
            rejected(broker.execute, setup, Path(temporary) / "profile")
            broker.peer_uid = lambda: 33
            helper.chmod(0o777)
            rejected(broker.execute, setup, Path(temporary) / "profile")
        finally:
            broker.load_backend, broker.peer_uid, broker.HELPER = original_backend, original_peer, original_helper


def test_host_broker_read_validation(broker) -> None:
    events = []
    class Rejected(RuntimeError):
        pass
    profile = SimpleNamespace(client_uid=33, asterisk_container="asterisk")
    original = broker.load_backend, broker.peer_uid, broker.PROGRAMS, broker.subprocess.run
    def launch(argv, **kwargs):
        events.append("launch")
        return subprocess.CompletedProcess(argv, 0, b"ok", b"")
    backend = SimpleNamespace(
        BackendError=Rejected, load_profile=lambda _: profile,
        validate_active_profile=lambda _: events.append("mutation"),
        validate_read_profile=lambda _: events.append("read"))
    try:
        broker.load_backend = lambda: backend
        broker.peer_uid = lambda: 33
        broker.PROGRAMS = {name: str(Path("/usr/bin/true").resolve()) for name in broker.PROGRAMS}
        broker.subprocess.run = launch
        reads = [
            {"schema": 1, "program": "asterisk-read", "args": ["-rx", "rpt lstats 641890"]},
            {"schema": 1, "program": "service-status", "args": [
                "show", "p25gateway-qa_p25.service", "--no-pager",
                "-p", "ActiveState", "-p", "NRestarts", "-p", "ActiveEnterTimestampMonotonic"]},
        ]
        reads.append({"schema": 1, "program": "service-status",
                      "args": ["show-batch", "asr-mqtt-qa_p25.service", "p25gateway-qa_p25.service"]})
        for value in reads:
            events.clear()
            result = broker.execute(request(broker, value))
            assert result["exitCode"] == 0
            assert events == ["read", "launch"]
        events.clear()
        broker.execute(request(broker, {"schema": 1, "program": "standard-link",
                                        "args": ["--manual-link", "disconnect", "qa_p25"]}))
        assert events == ["mutation", "launch"]
        events.clear()
        invalid = dict(request(broker, reads[0]), args=["-rx", "core reload"])
        rejected(broker.execute, invalid)
        assert not events
        broker.peer_uid = lambda: 34
        rejected(broker.execute, request(broker, reads[0]))
        assert not events
        broker.peer_uid = lambda: 33
        def reject_profile(_):
            events.append("read")
            raise Rejected("inventory incomplete")
        backend.validate_read_profile = reject_profile
        rejected(broker.execute, request(broker, reads[1]))
        assert events == ["read"]
    finally:
        broker.load_backend, broker.peer_uid, broker.PROGRAMS, broker.subprocess.run = original


def test_broker_response_transport() -> None:
    """Exercise actual buffered Python stdout, socket EOF and process exit."""
    fixture = """
import errno, importlib.util, os, subprocess, sys
from pathlib import Path
from types import SimpleNamespace
spec = importlib.util.spec_from_file_location("broker_fixture", sys.argv[1])
broker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker)
mode = sys.argv[2]
sys.argv = [sys.argv[1]]
if mode == "prebuffered":
    sys.stdout.write("fixture-private-buffer")
if mode == "write-error":
    def fail_write(*args):
        raise OSError(errno.EIO, "fixture output failure")
    broker.os.write = fail_write
if mode in {"stopped-web", "invalid-mount", "invalid-profile", "backend-crash", "unauthorized-stopped"}:
    backend = broker.load_backend()
    broker.load_backend = lambda: backend
    def load_profile(_):
        if mode == "invalid-profile":
            raise backend.BackendError("container provisioning profile is unsafe")
        return SimpleNamespace(client_uid=os.getuid() + (mode == "unauthorized-stopped"))
    def validate(_):
        if mode == "backend-crash":
            raise RuntimeError("fixture unexpected backend failure")
        raise backend.BackendError("ASR container configuration mount changed" if mode == "invalid-mount"
                                   else "ASR web container is not running")
    backend.load_profile = load_profile
    backend.validate_active_profile = validate
    def unexpected_helper(*args, **kwargs):
        raise AssertionError("helper must not execute after readiness rejection")
    broker.subprocess.run = unexpected_helper
if mode in {"success", "helper-failure", "large", "unauthorized", "unexpected", "timeout"}:
    broker.HELPER = Path("/usr/bin/true").resolve()
    broker.load_backend = lambda: SimpleNamespace(
        load_profile=lambda _: SimpleNamespace(
            client_uid=os.getuid() + (mode == "unauthorized")),
        validate_active_profile=lambda _: None,
    )
    def run(*args, **kwargs):
        if mode == "unexpected":
            raise RuntimeError("fixture unexpected failure")
        if mode == "timeout":
            raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])
        assert kwargs["timeout"] == 1200
        return subprocess.CompletedProcess(
            args[0], 17 if mode == "helper-failure" else 0,
            "fixture-private-output" * (40000 if mode == "large" else 1),
            "fixture-private-error" if mode == "helper-failure" else "",
        )
    broker.subprocess.run = run
raise SystemExit(broker.main())
"""
    request_bytes = b'{"schema":1,"command":"dmr-plan","payload":{}}'

    def exchange(mode, disconnect=None, unbuffered=False):
        client, server = socket.socketpair()
        with client, server:
            client.settimeout(10)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            client.sendall(b"{" if mode in {"invalid", "prebuffered", "write-error"} else request_bytes)
            client.shutdown(socket.SHUT_WR)
            if disconnect == "before":
                client.close()
            argv = [sys.executable]
            if unbuffered:
                argv.append("-u")
            argv += ["-c", fixture, str(HERE / "asr-container-host-broker.py"), mode]
            with subprocess.Popen(argv, stdin=server, stdout=server,
                                  stderr=subprocess.PIPE) as process:
                server.close()
                try:
                    received = b""
                    if disconnect == "during":
                        received = client.recv(1024)
                        assert received and b"fixture-private-output" in received
                        client.close()
                    elif disconnect is None:
                        while chunk := client.recv(65536):
                            received += chunk
                    _, error = process.communicate(timeout=10)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                return process.returncode, received, error.decode()

    def delivered(mode, expected, unbuffered=False):
        status, raw, diagnostic = exchange(mode, unbuffered=unbuffered)
        assert status == 0 and not diagnostic, (status, diagnostic)
        response = json.loads(raw)
        assert set(response) == {"schema", "exitCode", "stdout", "stderr"}
        assert response["schema"] == 1 and response["exitCode"] == expected, response
        return response

    def abandoned(mode, expected, when, unbuffered=False):
        status, _, diagnostic = exchange(mode, when, unbuffered)
        assert status == 0, (status, diagnostic)
        assert diagnostic == (
            "ASR broker: client disconnected during response; "
            f"response not delivered (exitCode={expected})\n"
        ), diagnostic

    assert "not valid JSON" in delivered("invalid", 1)["stderr"]
    # Even malformed requests may be abandoned before the buffered flush.
    abandoned("invalid", 1, "before")
    abandoned("invalid", 1, "before", unbuffered=True)
    abandoned("prebuffered", 1, "before")
    status, _, diagnostic = exchange("write-error", "before")
    assert status != 0 and "fixture output failure" in diagnostic
    if not hasattr(socket, "SO_PEERCRED") or not Path("/usr/bin/true").is_file():
        print("broker peer/helper socket cases skipped: Linux fixture unavailable")
        return
    assert delivered("success", 0)["stdout"] == "fixture-private-output"
    assert "not authorized" in delivered("unauthorized", 1)["stderr"]
    for mode, message in (("stopped-web", "ASR web container is not running"),
                          ("invalid-mount", "ASR container configuration mount changed"),
                          ("invalid-profile", "container provisioning profile is unsafe"),
                          ("unauthorized-stopped", "broker peer is not authorized")):
        response = delivered(mode, 1)
        assert not response["stdout"] and json.loads(response["stderr"]) == {"ok": False, "error": message}
        abandoned(mode, 1, "before")
    status, _, diagnostic = exchange("backend-crash")
    assert status != 0 and "fixture unexpected backend failure" in diagnostic
    assert delivered("helper-failure", 17)["stderr"] == "fixture-private-error"
    abandoned("success", 0, "before")
    abandoned("unauthorized", 1, "before")
    abandoned("helper-failure", 17, "before")
    abandoned("large", 0, "during")
    abandoned("large", 0, "during", unbuffered=True)
    assert delivered("large", 0)["stdout"] == "fixture-private-output" * 40000
    assert delivered("large", 0, unbuffered=True)["stdout"] == "fixture-private-output" * 40000
    # An unrelated execution failure still exits nonzero, even if abandoned.
    status, _, diagnostic = exchange("unexpected", "before")
    assert status != 0 and "fixture unexpected failure" in diagnostic
    status, _, diagnostic = exchange("timeout", "before")
    assert status != 0 and "TimeoutExpired" in diagnostic
    assert delivered("success", 0)["stdout"] == "fixture-private-output"


def test_asterisk_adapter(adapter) -> None:
    assert adapter.HOST_COMMAND_TIMEOUT <= 5
    assert adapter.CLIENT_SOCKET_TIMEOUT <= 6
    for args in (
        ["-rx", "rpt stats 1001"],
        ["-rx", "rpt lstats 123456"],
        ["-rx", "rpt show channels 1999"],
        ["-rx", "rpt cmd 123456 ilink 3 1001"],
        ["-rx", "rpt cmd 123456 ilink 11 1001"],
        ["-rx", "module show like chan_usrp.so"],
    ):
        assert adapter.validate_command(args)
    for args in (
        [], ["-r"], ["-rx", "core stop now"],
        ["-rx", "echolink show nodes"],
        ["-rx", "rpt cmd 1 ilink 3 1001"],
        ["-rx", "rpt cmd 123456 ilink 3 1001;id"],
        ["-rx", "rpt lstats 1001\ncore stop now"],
        ["-rx", "rpt cmd 123456 ilink 4 1001"],
        ["-rx", "channel request hangup usrp/127.0.0.1:31001:31002"],
        ["-rx", "rpt stats 1001", "extra"],
    ):
        rejected(adapter.validate_command, args)
    profile = SimpleNamespace(asr_config=Path("/state/asr"))
    records = Path("/state/installations")
    values = {
        Path("/state/asr/config.json"): {
            "node": 123456,
            "bridges": [{"id": "qa_m17", "node": "1001"},
                        {"id": "unowned", "node": "1002"},
                        {"id": "qa_dmr", "node": "1003", "cardType": "dmr_net",
                         "backendMode": "managed", "managedNetControl": True,
                         "setupPorts": {"usrp_rx": 31001, "usrp_tx": 31002},
                         "managedTargetFile": "/opt/allscan-reimagined-bridges/qa_dmr/tgif-run/net-target"}],
        },
        records / "qa_m17.json": {"bridgeId": "qa_m17", "bridgeNode": 1001},
    }
    loader = lambda path: values[path]
    for command in ("module show like chan_usrp.so", "rpt stats 123456",
                    "rpt lstats 123456", "rpt cmd 123456 ilink 3 1001",
                    "rpt cmd 123456 ilink 11 1001",
                    "rpt cmd 1001 ilink 3 123456"):
        adapter.authorize_command(command, profile, loader, records)
    for command in ("rpt stats 1001", "rpt lstats 999999",
                    "echolink show nodes",
                    "rpt cmd 123456 ilink 3 1002",
                    "rpt cmd 123456 ilink 3 9999"):
        rejected(adapter.authorize_command, command, profile, loader, records)
    adapter.authorize_command("rpt stats 1003", profile, loader, records,
                              allow_pending=True)
    adapter.authorize_command("rpt show channels 1003", profile, loader, records,
                              allow_pending=True)
    rejected(adapter.authorize_command, "rpt stats 1003", profile, loader, records)
    values[Path("/state/asr/config.json")]["bridges"][-1]["managedTargetFile"] = "/tmp/net-target"
    rejected(adapter.authorize_command, "rpt stats 1003", profile, loader, records,
             allow_pending=True)
    values[Path("/state/asr/config.json")] = {
        "node": 123456, "netBridgeMode": "m17",
        "bridges": [
            {"id": "qa_m17", "node": "1999", "mode": "m17", "cardType": "m17_net"},
            {"id": "qa_p25", "node": "1999", "mode": "p25", "cardType": "p25_net"},
        ],
    }
    adapter.authorize_command("rpt cmd 123456 ilink 3 1999", profile, loader, records)
    values[Path("/state/asr/config.json")]["netBridgeMode"] = "p25"
    rejected(adapter.authorize_command, "rpt cmd 123456 ilink 3 1999", profile, loader, records)

    reader = (HERE / "asr-asterisk-read.sh").read_text(encoding="utf-8")
    assert 'run_asterisk -rx "echolink show nodes"' not in reader
    assert 'Unsafe EchoLink CLI operation is still enabled.' in reader


def test_standard_link(module):
    profile = SimpleNamespace(asr_config=Path("/state/asr"), client_uid=33, client_gid=33,
                              asterisk_container="asterisk-fixture")
    installations = Path("/state/installations")
    bridge = {"id": "qa_p25", "node": "1001", "mode": "p25", "cardType": "standard"}
    record = {"bridgeId": "qa_p25", "bridgeNode": 1001, "bridgeType": "p25"}
    config = {"node": "123456", "bridges": [bridge]}
    def loader(path, *args):
        if path == profile.asr_config / "config.json": return config
        if path == installations / "qa_p25.json": return record
        raise RuntimeError("Missing owned installation")
    original_owned = module.owned_doorway
    def doorway(*args): return original_owned(*args, loader=loader, installations=installations)
    assert doorway(profile, "qa_p25") == ("123456", "1001")
    rejected(doorway, profile, "../qa")
    rejected(doorway, profile, "unowned")
    for field, bad in (("cardType", "p25_net"), ("node", "1999"), ("mode", "ysf")):
        previous = bridge[field]; bridge[field] = bad
        rejected(doorway, profile, "qa_p25")
        bridge[field] = previous
    config["bridges"].append({**bridge, "id": "other"})
    rejected(doorway, profile, "qa_p25")
    config["bridges"].pop()
    record["bridgeNode"] = 1002
    rejected(doorway, profile, "qa_p25")
    record["bridgeNode"] = 1001
    record["role"] = "net"
    rejected(doorway, profile, "qa_p25")
    record.pop("role")
    original_authorize = module.asterisk.authorize_command
    calls = []
    def execute(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "fixture", "")
    try:
        module.owned_doorway = doorway
        module.asterisk.authorize_command = lambda command, profile: original_authorize(command, profile, lambda p: loader(p), installations)
        run = module.container_runner(profile, "qa_p25", "123456", "1001", execute)
        for command in (("rpt", "localnodes"), ("rpt", "lstats", "123456"),
                        ("rpt", "cmd", "123456", "ilink", "11", "1001"),
                        ("rpt", "cmd", "1001", "ilink", "3", "123456")):
            assert run(command) == "fixture"
        assert all(c[:5] == ["/usr/bin/docker", "exec", "asterisk-fixture", "/usr/sbin/asterisk", "-rx"] for c in calls)
        for bad in (("core", "reload"), ("rpt", "cmd", "123456", "ilink", "3", "1999"),
                    ("rpt", "lstats", "999999"), ("rpt", "cmd", "123456", "ilink", "3", "1001;id")):
            rejected(run, bad)
        record["bridgeNode"] = 1002
        rejected(run, ("rpt", "localnodes"))
        assert len(calls) == 4
    finally:
        module.owned_doorway = original_owned
        module.asterisk.authorize_command = original_authorize


def test_standard_link_recovery(module):
    profile = SimpleNamespace()
    config = {"node":"1800", "requiredAllStarLinks":["555555"], "bridges":[
        {"id":"qa_held","node":"1801","cardType":"standard","fixedBridgeRecovery":True,"manualDisconnect":True},
        {"id":"qa_active","node":"1802","cardType":"standard","fixedBridgeRecovery":True},
        {"id":"qa_net","node":"1999","cardType":"m17_net","fixedBridgeRecovery":True},
        {"id":"qa_legacy","node":"1999","cardType":"standard","fixedBridgeRecovery":True},
        {"id":"qa_optout","node":"1803","cardType":"standard","fixedBridgeRecovery":False},
        {"id":"qa_quiesced","node":"1804","cardType":"standard","fixedBridgeRecovery":True},
        {"id":"qa_unowned","node":"1805","cardType":"standard","fixedBridgeRecovery":True},
        {"id":"qa_reverse","node":"1806","cardType":"standard","fixedBridgeRecovery":True},
    ]}
    before = json.dumps(config,sort_keys=True)
    checked = []; commands = []; linked = {"1999"}; transitional = set()
    def doorway(_profile, identity):
        checked.append(identity)
        if identity not in {"qa_active","qa_reverse"}: raise RuntimeError("unowned")
        return "1800", "1802" if identity == "qa_active" else "1806"
    def runner_factory(_profile, identity, main, node):
        def run(args):
            command=tuple(args); commands.append(command)
            if command == ("rpt","localnodes"): return "Node\n1800\n1801\n1802\n1806\n1999\n"
            if command == ("rpt","lstats","1800"): return "NODE PEER STATE\n" + "".join(f"{n} 127.0.0.1 {'CONNECTING' if n in transitional else 'ESTABLISHED'}\n" for n in sorted(linked))
            if command == ("rpt","cmd","1800","ilink","3","1802"): linked.add("1802"); return ""
            if command == ("rpt","cmd","1800","ilink","3","1806"): return ""
            if command == ("rpt","cmd","1806","ilink","3","1800"): linked.add("1806"); return ""
            raise AssertionError(command)
        return run
    def recover(): return module.recover_owned_links(profile, config, {"1804"}, doorway=doorway, runner_factory=runner_factory, sleeper=lambda _:None)
    result=recover()
    assert result["reconnected"] == ["1802","1806"] and result["failed"] == ["1805"]
    assert result["manualHeldNodes"] == ["1801"] and result["unavailable"] == ["1999"]
    assert checked == ["qa_active","qa_unowned","qa_reverse"] and linked == {"1802","1806","1999"}
    assert json.dumps(config,sort_keys=True) == before
    commands.clear()
    assert recover()["alreadyLinked"] == ["1802","1806"]
    assert not any(cmd[:2] == ("rpt","cmd") for cmd in commands)
    commands.clear(); transitional.add("1802")
    pending = recover()
    assert pending["pending"] == ["1802"] and pending["alreadyLinked"] == ["1806"]
    assert not any(cmd[:2] == ("rpt","cmd") for cmd in commands)
    # With a managed M17 connector still negotiating, generic recovery must
    # not issue ilink, even if the local Asterisk doorway already exists.
    config["bridges"][1].update(mode="m17", backendMode="managed")
    linked.discard("1802"); transitional.clear(); commands.clear()
    original_ready = module.recovery.m17_transport_ready
    try:
        module.recovery.m17_transport_ready = lambda target: not target.get("managedM17")
        assert recover()["pending"] == ["1802"]
        assert not any(cmd[:2] == ("rpt","cmd") for cmd in commands)
        module.recovery.m17_transport_ready = lambda target: True
        assert recover()["reconnected"] == ["1802"]
    finally:
        module.recovery.m17_transport_ready = original_ready


def test_payload_validators(digital, dmr_planner) -> None:
    good = digital.DigitalSettings("p25", "qa_p25", "N0CALL", 1234567, 10200,
                                   "reflector.example", 41000, "P25", 1002, "net")
    assert digital.validate(good).bridge_id == "qa_p25"
    for change in (
        {"bridge_id": "../p25"}, {"bridge_id": "qa;id"},
        {"destination": 1}, {"destination": 9999},
        {"reflector_host": "host;id"}, {"reflector_host": "/tmp/socket"},
        {"reflector_port": 0}, {"bridge_node": 1000}, {"bridge_node": 2000},
        {"bridge_role": "container"}, {"title": "bad\nunit"},
    ):
        rejected(digital.validate, digital.DigitalSettings(**{**good.__dict__, **change}))
    dmr = dmr_planner.DmrSettings("qa_dmr", "N0CALL", 1234567, 11111,
                                  title="DMR Net Bridge", bridge_role="net")
    assert dmr_planner.validate(dmr).bridge_id == "qa_dmr"
    # Net DMR accepts the idle sentinel only; Standard DMR still requires
    # a real fixed talkgroup. Boolean inputs must never count as integers.
    idle = dmr_planner.DmrSettings(**{**dmr.__dict__, "talkgroup": 0})
    assert dmr_planner.validate(idle).talkgroup == 0
    rejected(dmr_planner.validate, dmr_planner.DmrSettings(**{
        **idle.__dict__, "bridge_role": "standard"}))
    assert dmr_planner.network_id(1234567, 4) == 123456704
    assert dmr_planner.network_id(1234567, None) == 123456701
    assert dmr_planner.network_id(314133, None) == 314133
    for change in (
        {"bridge_id": "qa_dmr.service"}, {"bridge_id": "qa_dmr;id"},
        {"dmr_id": 0}, {"talkgroup": -1}, {"talkgroup": False}, {"talkgroup": True},
        {"talkgroup": 0.0}, {"talkgroup": 16_777_216}, {"talkgroup": 4000},
        {"bridge_node": 2000}, {"bridge_node": 1005},
        {"bridge_role": "docker"}, {"title": "bad\nunit"},
    ):
        rejected(dmr_planner.validate, dmr_planner.DmrSettings(**{**dmr.__dict__, **change}))





def test_mqtt_secrets_metadata_migration(host_installer) -> None:
    profile = SimpleNamespace(client_uid=33, client_gid=33)
    regular = SimpleNamespace(st_uid=33, st_gid=33, st_mode=stat.S_IFREG | 0o600, st_nlink=1)
    parent = SimpleNamespace(st_uid=0, st_gid=33, st_mode=stat.S_IFDIR | 0o775)
    assert host_installer.mqtt_secrets_metadata_is_safe(regular, parent, profile)
    assert host_installer.mqtt_secrets_metadata_is_safe(
        SimpleNamespace(st_uid=0, st_gid=0, st_mode=stat.S_IFREG | 0o600, st_nlink=1),
        parent, profile,
    )
    for unsafe_file in (
        SimpleNamespace(st_uid=34, st_gid=33, st_mode=stat.S_IFREG | 0o600, st_nlink=1),
        SimpleNamespace(st_uid=33, st_gid=34, st_mode=stat.S_IFREG | 0o600, st_nlink=1),
        SimpleNamespace(st_uid=33, st_gid=33, st_mode=stat.S_IFREG | 0o640, st_nlink=1),
        SimpleNamespace(st_uid=33, st_gid=33, st_mode=stat.S_IFREG | 0o600, st_nlink=2),
        SimpleNamespace(st_uid=33, st_gid=33, st_mode=stat.S_IFLNK | 0o600, st_nlink=1),
    ):
        assert not host_installer.mqtt_secrets_metadata_is_safe(unsafe_file, parent, profile)
    assert not host_installer.mqtt_secrets_metadata_is_safe(
        regular, SimpleNamespace(st_uid=0, st_gid=33, st_mode=stat.S_IFDIR | 0o777), profile,
    )
    assert not host_installer.mqtt_secrets_metadata_is_safe(
        regular, SimpleNamespace(st_uid=0, st_gid=34, st_mode=stat.S_IFDIR | 0o775), profile,
    )


def test_mosquitto_credential_metadata_migration(host_installer) -> None:
    safe_root = SimpleNamespace(st_uid=0, st_gid=188, st_mode=stat.S_IFREG | 0o640, st_nlink=1)
    safe_daemon = SimpleNamespace(st_uid=188, st_gid=188, st_mode=stat.S_IFREG | 0o640, st_nlink=1)
    assert host_installer.mosquitto_credential_metadata_is_safe(safe_root, 188, 188)
    assert host_installer.mosquitto_credential_metadata_is_safe(safe_daemon, 188, 188)
    for unsafe in (
        SimpleNamespace(st_uid=33, st_gid=188, st_mode=stat.S_IFREG | 0o640, st_nlink=1),
        SimpleNamespace(st_uid=0, st_gid=189, st_mode=stat.S_IFREG | 0o640, st_nlink=1),
        SimpleNamespace(st_uid=0, st_gid=188, st_mode=stat.S_IFREG | 0o644, st_nlink=1),
        SimpleNamespace(st_uid=0, st_gid=188, st_mode=stat.S_IFREG | 0o640, st_nlink=2),
        SimpleNamespace(st_uid=0, st_gid=188, st_mode=stat.S_IFLNK | 0o640, st_nlink=1),
    ):
        assert not host_installer.mosquitto_credential_metadata_is_safe(unsafe, 188, 188)


def test_ysf_net_startup_migration(host_installer) -> None:
    legacy = "[General]\nCallsign=KE7WIL\n\n[Network]\n# Startup=EXAMPLE\nStartup=KE7WIL-ASR\nInactivityTimeout=0\n\n[YSF Network]\nEnable=1\n"
    migrated, changed = host_installer.disconnected_ysf_net_config(legacy)
    assert changed
    assert "# Startup=EXAMPLE\nStartup=\n" in migrated
    assert "Startup=KE7WIL-ASR" not in migrated
    stable, changed = host_installer.disconnected_ysf_net_config(migrated)
    assert not changed and stable == migrated
    for invalid in (
        "[Network]\nInactivityTimeout=0\n",
        "[Network]\nStartup=ONE\nStartup=TWO\n",
        "[General]\nStartup=WRONG-SECTION\n",
    ):
        try:
            host_installer.disconnected_ysf_net_config(invalid)
            raise AssertionError("invalid YSF startup configuration was accepted")
        except RuntimeError:
            pass



def test_managed_m17_bind_migration(host_installer) -> None:
    config = {"bridges": [
        {"id": "m17_net", "mode": "m17", "cardType": "m17_net",
         "backendMode": "managed", "m17BindAddress": "127.0.0.1",
         "m17UsrpBindAddress": "127.0.0.1"},
        {"id": "m17_display", "mode": "m17", "backendMode": "display_only",
         "m17BindAddress": "127.0.0.1"},
    ]}
    assert host_installer.managed_m17_external_bind(config) is True
    assert config["bridges"][0]["m17BindAddress"] == "0.0.0.0"
    assert config["bridges"][0]["m17UsrpBindAddress"] == "127.0.0.1"
    assert config["bridges"][1]["m17BindAddress"] == "127.0.0.1"
    assert host_installer.managed_m17_external_bind(config) is False


def test_zello_relay_startup_reset(zello_installer) -> None:
    upstream = '''import asyncio\nimport math\nimport os\nimport struct\nUSRP_GAIN_RX_DB = int(os.environ.get('USRP_GAIN_RX_DB', 0))\nUSRP_GAIN_TX_DB = int(os.environ.get('USRP_GAIN_TX_DB', 0))\n\ndef db_to_linear(db):\n    return math.pow(10, db / 10)\n\ndef _write_relay_state(active):\n    pass\n\nclass USRPController(asyncio.DatagramProtocol):\n    def __init__(self, usrp_ptt, zello_ptt):\n        self._transport = None\n\n        self._usrp_ptt = usrp_ptt\n        self._zello_ptt = zello_ptt\n        self._usrp_gain_rx = db_to_linear(USRP_GAIN_RX_DB)\n        self._usrp_gain_tx = db_to_linear(USRP_GAIN_TX_DB)\n\n    def connection_made(self, transport):\n        self._transport = transport\n\n    def datagram_received(self, data, addr):\n        ptt = self._frame_ptt_state(data)\n        if not ptt:\n            if self._usrp_ptt.is_set():\n                _write_relay_state(False)\n            self._usrp_ptt.clear()\n            return\n\n        if not self._usrp_ptt.is_set():\n            _write_relay_state(True)\n        self._usrp_ptt.set()\n        frame = data[32:]\n        loop = asyncio.get_running_loop()\n        loop.create_task(self._stream_out.write(frame))\n\n    async def _tx_frame(self, pcm):\n        header = b'USRP'\n        frame = header + pcm\n        self._tx(frame)\n'''
    with tempfile.TemporaryDirectory(prefix="asr-zello-runtime-test-") as temporary:
        root = Path(temporary)
        source = root / "source"
        (source / "asl_zello_bridge").mkdir(parents=True)
        (source / "asl_zello_bridge/usrp.py").write_text(upstream, encoding="utf-8")
        (source / "asl_zello_bridge/zello.py").write_text(ZELLO_FIXTURE, encoding="utf-8")
        first = root / "first"
        zello_installer.prepare_runtime_source(source, first)
        patched = (first / "asl_zello_bridge/usrp.py").read_text(encoding="utf-8")
        assert "self._zello_ptt = zello_ptt\n        _write_relay_state(False)" in patched
        assert "return math.pow(10, db / 20)" in patched
        assert "USRP_GAIN_RX_DB = float(os.environ.get('USRP_GAIN_RX_DB', 0))" in patched
        assert "USRP_GAIN_TX_DB = float(os.environ.get('USRP_GAIN_TX_DB', 0))" in patched
        assert "def _commit_usrp_off(self):" in patched
        zello_patched = (first / "asl_zello_bridge/zello.py").read_text(encoding="utf-8")
        assert "_ke7wil_zello_is_kicked(user)" in zello_patched
        assert "_ke7wil_zello_clear_kick(user)" in zello_patched
        second = root / "second"
        zello_installer.prepare_runtime_source(first, second)
        assert (second / "asl_zello_bridge/usrp.py").read_text(encoding="utf-8") == patched
        assert (second / "asl_zello_bridge/zello.py").read_text(encoding="utf-8") == zello_patched
        # The older upstream lacks the relay-state hooks required for safe
        # debounce. Reject it rather than silently removing relay reporting.
        legacy = root / "legacy"
        (legacy / "asl_zello_bridge").mkdir(parents=True)
        (legacy / "asl_zello_bridge/zello.py").write_text(ZELLO_FIXTURE, encoding="utf-8")
        (legacy / "asl_zello_bridge/usrp.py").write_text(
            upstream.replace("            if self._usrp_ptt.is_set():\n                _write_relay_state(False)\n", "")
                    .replace("            _write_relay_state(True)\n", ""), encoding="utf-8")
        try:
            zello_installer.prepare_runtime_source(legacy, root / "rejected")
        except zello_installer.InstallError as exc:
            assert "unsupported Zello USRP runtime" in str(exc)
        else:
            raise AssertionError("unsafe legacy Zello runtime accepted")


def test_zello_audio_meter_runtime(zello_installer) -> None:
    """Run the actual patched PCM math and check both instrumentation edges."""
    import ast
    import math
    import struct
    with tempfile.TemporaryDirectory(prefix="asr-zello-audio-meter-") as temporary:
        root = Path(temporary)
        source = root / "source"
        (source / "asl_zello_bridge").mkdir(parents=True)
        # A source checkout is optional; this fixture tests the supported
        # syntax and exact patch points without credentials or network access.
        source_ast = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        fixture_fn = next(node for node in source_ast.body if isinstance(node, ast.FunctionDef)
                          and node.name == "test_zello_relay_startup_reset")
        fixture_assignment = next(node for node in fixture_fn.body if isinstance(node, ast.Assign)
                                  and any(isinstance(target, ast.Name) and target.id == "upstream"
                                          for target in node.targets))
        source_text = ast.literal_eval(fixture_assignment.value)
        (source / "asl_zello_bridge/usrp.py").write_text(source_text)
        (source / "asl_zello_bridge/zello.py").write_text(ZELLO_FIXTURE, encoding="utf-8")
        target = root / "target"
        zello_installer.prepare_runtime_source(source, target)
        patched = (target / "asl_zello_bridge/usrp.py").read_text()
        tree = ast.parse(patched)
        pcm_fn = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                      and node.name == "_asr_audio_meter_pcm")
        namespace = {"math": math, "struct": struct}
        exec(compile(ast.Module(body=[pcm_fn], type_ignores=[]), '<zello-pcm-meter>', 'exec'), namespace)
        measure = namespace["_asr_audio_meter_pcm"]
        assert measure(b'') == (0, 0.0)
        assert measure(b'\x01') == (0, 0.0)
        assert measure(None) == (0, 0.0)
        assert measure('bad') == (0, 0.0)
        assert measure(b'\x00' * 642) == (0, 0.0)
        assert measure(memoryview(struct.pack('<160h', *([1000] * 160)))) == (1000, 1000.0)
        assert measure(bytearray(struct.pack('<160h', *([1000] * 160)))) == (1000, 1000.0)
        assert measure(struct.pack('<160h', *([32767] * 160))) == (32767, 32767.0)
        assert measure(struct.pack('<160h', *([1] * 160))) == (1, 1.0)
        assert measure(struct.pack('<160h', *([0] * 160))) == (0, 0.0)
        assert measure(struct.pack('<160h', *([1000] * 160))) == (1000, 1000.0)
        assert measure(struct.pack('<160h', *([-1000] * 160))) == (1000, 1000.0)
        assert measure(struct.pack('<160h', *([-32768] * 160))) == (32768, 32768.0)
        peak, rms = measure(struct.pack('<160h', *([1000] * 80 + [-1000] * 80)))
        assert peak == 1000 and rms == 1000
        peak, rms = measure(struct.pack('<160h', *([1000] * 80 + [0] * 80)))
        assert peak == 1000 and abs(rms - math.sqrt(500000)) < .01
        assert "self._asr_meter_sample('outbound', frame)" in patched
        assert "self._asr_meter_sample('inbound', pcm)" in patched
        assert patched.index("self._asr_meter_sample('outbound', frame)") < patched.index('loop.create_task(self._stream_out.write(frame))')
        assert patched.index("self._asr_meter_sample('inbound', pcm)") < patched.index('frame = header + pcm')
        assert "now - self._asr_meter_last_write < 0.25" in patched
        assert "except (OSError, ValueError, TypeError):" in patched
        assert "os.replace(tmp, path)" in patched
        assert "_asr_meter_tempfile.mkstemp(prefix='.audio-meter.', dir='/run/zello')" in patched
        assert "os.fchmod(handle.fileno(), 0o644)" in patched
        assert "os.unlink(tmp)" in patched
        assert "'/run/zello/audio-meter.json'" in patched
        assert "_asr_meter_json.dump(self._asr_meter, handle)" in patched
        # Execute the installed sample publisher itself without writing into
        # /run or opening any sockets. Verify rate limiting and fail-open IO.
        import types
        from unittest.mock import patch, mock_open
        controller = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                          and node.name == 'USRPController')
        sample_method = next(node for node in controller.body if isinstance(node, ast.FunctionDef)
                             and node.name == '_asr_meter_sample')
        sample_ns = {
            '_asr_audio_meter_pcm': measure, '_asr_meter_time': types.SimpleNamespace(time=lambda: 100.0),
            '_asr_meter_json': __import__('json'), 'os': os, '_asr_meter_tempfile': __import__('tempfile'),
        }
        exec(compile(ast.Module(body=[sample_method], type_ignores=[]), '<zello-meter-publisher>', 'exec'), sample_ns)
        publish = sample_ns['_asr_meter_sample']
        fake = types.SimpleNamespace(_asr_meter={
            'inboundAudioPeak': 0, 'inboundAudioRms': 0.0, 'inboundAudioEpoch': 0.0,
            'outboundAudioPeak': 0, 'outboundAudioRms': 0.0, 'outboundAudioEpoch': 0.0,
        }, _asr_meter_last_write=0.0)
        import tempfile as meter_tempfile
        # Use real exclusive temporary files, redirecting the runtime mount
        # into a scratch directory; assert atomic replacement and cleanup.
        actual_mkstemp = meter_tempfile.mkstemp
        def scratch_mkstemp(*, prefix, dir):
            assert prefix == '.audio-meter.' and dir == '/run/zello'
            return actual_mkstemp(prefix=prefix, dir=str(root))
        actual_replace = os.replace
        def scratch_replace(src, dest):
            assert dest == '/run/zello/audio-meter.json'
            return actual_replace(src, root / 'audio-meter.json')
        with patch.object(meter_tempfile, 'mkstemp', side_effect=scratch_mkstemp), \
             patch.object(os, 'replace', side_effect=scratch_replace) as replace_mock:
            publish(fake, 'inbound', struct.pack('<160h', *([2000] * 160)))
            assert fake._asr_meter['inboundAudioPeak'] == 2000
            assert fake._asr_meter['inboundAudioRms'] == 2000.0
            assert fake._asr_meter['inboundAudioEpoch'] == 100.0
            assert fake._asr_meter['outboundAudioEpoch'] == 0.0
            assert replace_mock.call_count == 1
            assert not list(root.glob('.audio-meter.*')), 'successful publish left temporary file'
            publish(fake, 'outbound', struct.pack('<160h', *([-500] * 160)))
            assert fake._asr_meter['outboundAudioPeak'] == 500
            assert fake._asr_meter['outboundAudioRms'] == 500.0
            assert replace_mock.call_count == 1, 'meter write rate limiting failed'
            publish(fake, 'outbound', b'')
            assert fake._asr_meter['outboundAudioPeak'] == 500
            publish(fake, 'bogus', struct.pack('<160h', *([2000] * 160)))
            assert 'bogusAudioPeak' not in fake._asr_meter
            publish(fake, 'inbound', b'\x01')
            publish(fake, 'inbound', b'\x00' * 642)
            publish(fake, 'inbound', None)
            publish(fake, 'inbound', 'bad')
            assert fake._asr_meter['inboundAudioPeak'] == 2000
            assert replace_mock.call_count == 1, 'invalid frames wrote telemetry'
        sample_ns['_asr_meter_time'] = types.SimpleNamespace(time=lambda: 100.5)
        prior_write = fake._asr_meter_last_write
        with patch.object(meter_tempfile, 'mkstemp', side_effect=OSError('synthetic disk failure')):
            publish(fake, 'inbound', struct.pack('<160h', *([1000] * 160)))
            assert fake._asr_meter['inboundAudioPeak'] == 1000, 'monitoring failure interrupted audio'
            assert fake._asr_meter_last_write == prior_write, 'failed telemetry write delayed retries'
        with patch.object(meter_tempfile, 'mkstemp', side_effect=scratch_mkstemp), \
             patch.object(os, 'replace', side_effect=scratch_replace) as replace_mock:
            publish(fake, 'outbound', struct.pack('<160h', *([3000] * 160)))
            assert fake._asr_meter['outboundAudioPeak'] == 3000
            assert fake._asr_meter_last_write == 100.5, 'successful retry not timestamped'
            assert replace_mock.call_count == 1
            assert not list(root.glob('.audio-meter.*'))
        # Clock correction backward must not freeze telemetry until wall time
        # catches up with a previously observed epoch.
        sample_ns['_asr_meter_time'] = types.SimpleNamespace(time=lambda: 50.0)
        with patch.object(meter_tempfile, 'mkstemp', side_effect=scratch_mkstemp), \
             patch.object(os, 'replace', side_effect=scratch_replace):
            publish(fake, 'inbound', struct.pack('<160h', *([1500] * 160)))
            assert fake._asr_meter_last_write == 50.0
            assert fake._asr_meter['inboundAudioEpoch'] == 50.0
        sample_ns['_asr_meter_time'] = types.SimpleNamespace(time=lambda: 100.5)
        fake._asr_meter_last_write = 100.5
        # An atomic rename failure must not strand a scratch file, prevent
        # the next retry, or change any voice-path state.
        sample_ns['_asr_meter_time'] = types.SimpleNamespace(time=lambda: 101.0)
        with patch.object(meter_tempfile, 'mkstemp', side_effect=scratch_mkstemp), \
             patch.object(os, 'replace', side_effect=OSError('synthetic rename failure')):
            publish(fake, 'inbound', struct.pack('<160h', *([4000] * 160)))
            assert fake._asr_meter['inboundAudioPeak'] == 4000
            assert fake._asr_meter_last_write == 100.5
            assert not list(root.glob('.audio-meter.*')), 'failed rename left temporary file'
        # Permission and ownership are set before the file is published.
        # A real rename must expose a complete JSON object with safe mode.
        sample_ns['_asr_meter_time'] = types.SimpleNamespace(time=lambda: 120.0)
        with patch.object(meter_tempfile, 'mkstemp', side_effect=scratch_mkstemp), \
             patch.object(os, 'replace', side_effect=scratch_replace):
            publish(fake, 'outbound', struct.pack('<160h', *([6000] * 160)))
        published = root / 'audio-meter.json'
        assert published.is_file() and published.stat().st_mode & 0o777 == 0o644
        assert published.stat().st_nlink == 1
        assert __import__('json').loads(published.read_text())['outboundAudioPeak'] == 6000
        assert not list(root.glob('.audio-meter.*'))
        # Verify 30 independently measured audio frames (including clipped
        # extremes and silence) and that no frame writes audio recordings.
        for i in range(30):
            value = -32768 if i == 0 else 32767 if i == 1 else (i - 15) * 1000
            frame = struct.pack('<160h', *([value] * 160))
            peak, rms = measure(frame)
            assert peak == abs(value) and rms == abs(value), (i, peak, rms)
            fake._asr_meter_last_write = 0.0
            sample_ns['_asr_meter_time'] = types.SimpleNamespace(time=lambda i=i: 200.0 + i)
            with patch.object(meter_tempfile, 'mkstemp', side_effect=scratch_mkstemp), \
                 patch.object(os, 'replace', side_effect=scratch_replace):
                publish(fake, 'inbound' if i % 2 == 0 else 'outbound', frame)
            telemetry = __import__('json').loads((root / 'audio-meter.json').read_text())
            direction = 'inbound' if i % 2 == 0 else 'outbound'
            assert telemetry[direction + 'AudioPeak'] == abs(value)
            assert telemetry[direction + 'AudioRms'] == abs(value)
            assert telemetry[direction + 'AudioEpoch'] == 200.0 + i
            assert len(telemetry) == 6 and not list(root.glob('.audio-meter.*'))
        import py_compile
        py_compile.compile(str(target / "asl_zello_bridge/usrp.py"), doraise=True)


def test_zello_qualified_runtime(zello_installer) -> None:
    """Exercise the exact qualified relay/debounce source when available.

    CI environments without the separately maintained upstream source still
    run the synthetic compatibility and negative tests above.
    """
    source_env = os.environ.get("ASR_ZELLO_QUALIFIED_SOURCE", "").strip()
    if not source_env:
        return
    source = Path(source_env)
    original = source / "asl_zello_bridge/usrp.py"
    assert original.is_file(), f"qualified Zello runtime missing: {original}"
    import hashlib
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    assert digest == "4fae84a8458d89b12a46b43c5bb75d6f20e685c268bb2496df083cff5508b3fc", (
        f"qualified Zello source drifted: {digest}")
    with tempfile.TemporaryDirectory(prefix="asr-zello-qualified-") as temporary:
        # Copy only the qualified USRP source, never credential symlinks or
        # other unrelated files from the upstream checkout.
        sanitized = Path(temporary) / "source"
        (sanitized / "asl_zello_bridge").mkdir(parents=True)
        (sanitized / "asl_zello_bridge/usrp.py").write_bytes(original.read_bytes())
        first = Path(temporary) / "first"
        second = Path(temporary) / "second"
        zello_installer.prepare_runtime_source(sanitized, first)
        zello_installer.prepare_runtime_source(first, second)
        patched = (first / "asl_zello_bridge/usrp.py").read_text(encoding="utf-8")
        assert patched == (second / "asl_zello_bridge/usrp.py").read_text(encoding="utf-8")
        assert "return math.pow(10, db / 20)" in patched
        assert "USRP_GAIN_RX_DB = float(os.environ.get('USRP_GAIN_RX_DB', 0))" in patched
        assert "USRP_GAIN_TX_DB = float(os.environ.get('USRP_GAIN_TX_DB', 0))" in patched
        assert "def _commit_usrp_off(self):" in patched
        assert "_write_relay_state(False)" in patched
        # Load the exact qualified, installer-patched runtime in a temporary
        # Python package. Exercise both real USRP methods with local fake
        # streams/transports; no sockets, Zello login or reflector traffic.
        import asyncio
        import importlib.util
        import math
        import struct
        import types
        from unittest.mock import patch, mock_open
        package = types.ModuleType('asl_zello_bridge')
        package.__path__ = [str(first / 'asl_zello_bridge')]
        stream = types.ModuleType('asl_zello_bridge.stream')
        stream.AsyncByteStream = type('AsyncByteStream', (), {})
        with patch.dict(sys.modules, {'asl_zello_bridge': package, 'asl_zello_bridge.stream': stream}):
            spec = importlib.util.spec_from_file_location('asl_zello_bridge.qualified_usrp', first / 'asl_zello_bridge/usrp.py')
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        assert abs(module.db_to_linear(6.0) - 10 ** (6 / 20)) < 1e-10
        assert abs(module.db_to_linear(-12.0) - 10 ** (-12 / 20)) < 1e-10
        assert module.db_to_linear(0.0) == 1.0
        events = []
        module._write_relay_state = lambda active: events.append(active)
        pcm = struct.pack('<160h', *([1000] * 160))
        async def run_qualified_audio():
            class FakeStream:
                def __init__(self):
                    self.frames = []
                async def write(self, frame):
                    self.frames.append(frame)
            class FakeTransport:
                def __init__(self):
                    self.frames = []
                def sendto(self, frame, address):
                    self.frames.append(frame)
            incoming = FakeStream()
            outgoing = FakeStream()
            usrp_ptt = asyncio.Event()
            zello_ptt = asyncio.Event()
            controller = module.USRPController(incoming, outgoing, usrp_ptt, zello_ptt)
            transport = FakeTransport()
            controller.connection_made(transport)
            controller._usrp_gain_rx = module.db_to_linear(6)
            controller._usrp_gain_tx = module.db_to_linear(-6)
            controller._asr_meter_last_write = 0
            with patch('builtins.open', mock_open()), patch.object(module.os, 'replace'), patch.object(module.os, 'chmod'):
                await controller._tx_frame(pcm)
                assert len(transport.frames) == 1
                sent = transport.frames[0]
                assert sent[:4] == b'USRP'
                actual_tx = struct.unpack('<160h', sent[32:])
                assert all(500 <= value <= 502 for value in actual_tx)
                assert controller._asr_meter['inboundAudioPeak'] == actual_tx[0]
                assert abs(controller._asr_meter['inboundAudioRms'] - actual_tx[0]) < .01
                assert controller._asr_meter['outboundAudioEpoch'] == 0.0
                # Incoming AllStar voice is post-gain when handed to Zello.
                header = await controller._tx_encode_state(ptt=True)
                controller.datagram_received(header + pcm, ('127.0.0.1', 12345))
                await asyncio.sleep(0)
                assert len(outgoing.frames) == 1
                actual_rx = struct.unpack('<160h', outgoing.frames[0])
                assert all(1994 <= value <= 1996 for value in actual_rx)
                assert controller._asr_meter['outboundAudioPeak'] == actual_rx[0]
                assert abs(controller._asr_meter['outboundAudioRms'] - actual_rx[0]) < .01
                assert usrp_ptt.is_set() and events == [False, True], (usrp_ptt.is_set(), events)
                assert controller._asr_meter['inboundAudioPeak'] == actual_tx[0]
                # Exercise independent neutral, minimum and maximum supported
                # gains against real patched USRP methods and PCM samples.
                for gain_db in (-20, 0, 12):
                    controller._usrp_gain_tx = module.db_to_linear(gain_db)
                    await controller._tx_frame(pcm)
                    latest_tx = struct.unpack('<160h', transport.frames[-1][32:])
                    expected = int(1000 * module.db_to_linear(gain_db))
                    assert all(abs(value - expected) <= 1 for value in latest_tx), (gain_db, latest_tx[0])
                    assert controller._asr_meter['inboundAudioPeak'] == latest_tx[0]
                    controller._usrp_gain_rx = module.db_to_linear(gain_db)
                    controller.datagram_received(header + pcm, ('127.0.0.1', 12345))
                    await asyncio.sleep(0)
                    latest_rx = struct.unpack('<160h', outgoing.frames[-1])
                    assert all(abs(value - expected) <= 1 for value in latest_rx), (gain_db, latest_rx[0])
                    assert controller._asr_meter['outboundAudioPeak'] == latest_rx[0]
                # Saturation must clip safely at the signed 16-bit boundary.
                controller._usrp_gain_tx = module.db_to_linear(12)
                loud_pcm = struct.pack('<160h', *([20000] * 160))
                await controller._tx_frame(loud_pcm)
                assert struct.unpack('<160h', transport.frames[-1][32:])[0] == 32767
                assert controller._asr_meter['inboundAudioPeak'] == 32767
                controller._usrp_gain_rx = module.db_to_linear(12)
                controller.datagram_received(header + loud_pcm, ('127.0.0.1', 12345))
                await asyncio.sleep(0)
                assert struct.unpack('<160h', outgoing.frames[-1])[0] == 32767
                assert controller._asr_meter['outboundAudioPeak'] == 32767
                # Zero PCM must stay zero at all gains even while PTT is on.
                await controller._tx_frame(bytes(320))
                assert controller._asr_meter['inboundAudioPeak'] == 0
                controller.datagram_received(header + bytes(320), ('127.0.0.1', 12345))
                await asyncio.sleep(0)
                assert controller._asr_meter['outboundAudioPeak'] == 0
                # A false PTT marker is not a voice frame or meter reading.
                previous_epoch = controller._asr_meter['outboundAudioEpoch']
                off = await controller._tx_encode_state(ptt=False)
                controller.datagram_received(off, ('127.0.0.1', 12345))
                assert controller._asr_meter['outboundAudioEpoch'] == previous_epoch
                if controller._usrp_off_handle is not None:
                    controller._usrp_off_handle.cancel()
            return controller
        asyncio.run(run_qualified_audio())
        import py_compile
        py_compile.compile(str(first / "asl_zello_bridge/usrp.py"), doraise=True)



def put(root: Path, logical: str, content: str) -> None:
    target = root / logical.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def test_p25_no_emulator_topology(digital, renderer) -> None:
    with tempfile.TemporaryDirectory(prefix="asr-p25-topology-") as temporary:
        root = Path(temporary)
        put(root, "/etc/os-release", "ID=debian\n")
        put(root, digital.CONFIG, json.dumps({"node": "641890", "bridges": []}) + "\n")
        put(root, digital.RPT, "[nodes]\n641890 = radio@127.0.0.1/641890,NONE\n[641890]\n")
        put(root, digital.MODULES, "load=app_rpt.so\n")
        p25 = digital.plan(root, digital.DigitalSettings(
            "p25", "qa_p25", "N0CALL", 1234567, 10200,
            "reflector.example", 41000, "P25", None, "net"))
        assert "emulator" not in p25["resources"]
        assert not any("md380-emu" in service for service in p25["services"])
        assert set(p25["services"]) == {
            "p25gateway-qa_p25.service", "mmdvm-bridge-qa_p25.service",
            "analog-bridge-qa_p25.service", "asr-mqtt-qa_p25.service",
        }
        units = renderer.service_units(p25)
        assert set(units) == {f"/etc/systemd/system/{service}" for service in p25["services"]}
        assert not any("md380-emu" in path or "md380-emu" in text
                       for path, text in units.items())

        nxdn = digital.plan(root, digital.DigitalSettings(
            "nxdn", "qa_nxdn", "N0CALL", 1234567, 10200,
            "reflector.example", 41000, "NXDN", None, "net"))
        assert "emulator" in nxdn["resources"]
        assert "md380-emu-qa_nxdn.service" in nxdn["services"]


class FakeClientSocket:
    def __init__(self, response: bytes):
        self.response = response
        self.sent = b""
        self.connected = ""
        self.connect_count = 0
        self.send_count = 0

    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def settimeout(self, _seconds): pass
    def connect(self, path):
        self.connected = path
        self.connect_count += 1
    def sendall(self, data):
        self.sent += data
        self.send_count += 1
    def shutdown(self, _how): pass
    def recv(self, _size):
        result, self.response = self.response, b""
        return result


def run_client(module, argv: list[str], response: dict | bytes, payload: bytes = b"{}"):
    fake = FakeClientSocket(response if isinstance(response, bytes) else json.dumps(response).encode())
    stdout, stderr = io.StringIO(), io.StringIO()
    old = (sys.argv, sys.stdin, sys.stdout, sys.stderr,
           module.socket.socket, os.environ.get("ASR_BROKER_TESTING"),
           os.environ.get("ASR_CONTAINER_HOST_SOCKET"), module.os.geteuid)
    try:
        sys.argv = argv
        sys.stdin = SimpleNamespace(buffer=io.BytesIO(payload))
        sys.stdout, sys.stderr = stdout, stderr
        module.socket.socket = lambda *_args, **_kwargs: fake
        module.os.geteuid = lambda: 1000
        os.environ["ASR_BROKER_TESTING"] = "1"
        os.environ["ASR_CONTAINER_HOST_SOCKET"] = "/tmp/asr-test-broker.sock"
        code = module.main()
    finally:
        (sys.argv, sys.stdin, sys.stdout, sys.stderr, module.socket.socket) = old[:5]
        module.os.geteuid = old[7]
        for name, value in (("ASR_BROKER_TESTING", old[5]),
                            ("ASR_CONTAINER_HOST_SOCKET", old[6])):
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return code, stdout.getvalue(), stderr.getvalue(), fake


def test_client_error_forwarding(setup_client, control_client) -> None:
    success = {"schema": 1, "exitCode": 0, "stdout": '{"ok":true}\n', "stderr": ""}
    code, stdout, stderr, fake = run_client(
        setup_client, ["asr-container-host-client.py", "net-bridge-reset"], success,
        payload=b'{"confirmation":"RESET NET BRIDGE"}')
    assert code == 0 and stdout == '{"ok":true}\n' and stderr == ""
    sent = json.loads(fake.sent)
    assert sent["command"] == "net-bridge-reset"
    assert sent["payload"] == {"confirmation": "RESET NET BRIDGE"}

    responses = (
        ({"schema": 1, "exitCode": 17, "stdout": "fallback detail\n",
          "stderr": "precise broker detail\n"}, "precise broker detail\n"),
        ({"schema": 1, "exitCode": 18, "stdout": "fallback broker detail\n",
          "stderr": ""}, "fallback broker detail\n"),
    )
    for response, expected in responses:
        code, stdout, stderr, fake = run_client(
            setup_client, ["asr-container-host-client.py", "p25-plan"], response)
        assert code == response["exitCode"] and stdout == "" and stderr == expected
        sent = json.loads(fake.sent)
        assert sent["command"] == "p25-plan" and sent["payload"] == {}

        code, stdout, stderr, fake = run_client(
            control_client,
            ["allscan-reimagined-p25-bridge-control", "status", "qa_p25"], response)
        assert code == response["exitCode"] and stdout == "" and stderr == expected
        sent = json.loads(fake.sent)
        assert sent["program"] == "p25" and sent["args"] == ["status", "qa_p25"]


def test_client_lost_mutating_response(setup_client, control_client, update_client) -> None:
    # An empty or truncated response is not a successful operation and must
    # never cause the client to send the mutating request a second time.
    cases = (
        (setup_client, ["asr-container-host-client.py", "net-bridge-reset"],
         {"schema": 1, "command": "net-bridge-reset", "payload": {}}, False),
        (control_client, ["allscan-reimagined-fixed-bridge-recovery",
                          "--manual-link", "disconnect", "qa_p25"],
         {"schema": 1, "program": "standard-link",
          "args": ["--manual-link", "disconnect", "qa_p25"]}, False),
        (update_client, ["asr-container-update-client.py", "--queue-update"],
         {"schema": 1, "update": "queue"}, True),
    )
    for module, argv, expected, updater in cases:
        for partial in (b"", b'{"schema":1,"exitCode":0'):
            code, stdout, stderr, fake = run_client(module, argv, partial, payload=b"" if updater else b"{}")
            assert code == 1
            assert json.loads(stdout if updater else stderr)["ok"] is False
            assert fake.connect_count == 1 and fake.send_count == 1
            assert json.loads(fake.sent) == expected


def test_pinned_update_offer(broker, update_client) -> None:
    offer = {"version":"1.0.0-beta.99", "sha256":"a" * 64}
    request = {"schema":1,"update":"queue","offer":offer}
    assert broker.read_request(io.BytesIO(json.dumps(request).encode()))["offer"] == offer
    for invalid in ({**request,"update":"check"}, {**request,"offer":dict(offer,url="https://example.invalid")}, {**request,"offer":dict(offer,sha256="x")}, {**request,"offer":dict(offer,version="../other")}):
        try:
            broker.read_request(io.BytesIO(json.dumps(invalid).encode()))
        except broker.BrokerError:
            pass
        else:
            raise AssertionError("invalid update offer accepted by broker")
    response = {"schema":1,"exitCode":0,"stdout":"{}","stderr":""}
    code,_,_,fake = run_client(update_client,["asr-container-update-client.py","--queue-update"],response,payload=json.dumps(offer).encode())
    assert code==0 and json.loads(fake.sent)==request
    code,_,_,fake = run_client(update_client,["asr-container-update-client.py","--queue-update"],response,payload=b'{"version":"bad"}')
    assert code==2 and fake.connect_count==0

def test_recovery(recovery) -> None:
    # The first cold-boot timer must not restart M17 already in the current netns.
    with tempfile.TemporaryDirectory(prefix="asr-m17-netns-") as temporary:
        root = Path(temporary)
        for pid in (10, 20, 30):
            (root / str(pid) / "ns").mkdir(parents=True)
        current = root / "10/ns/net"
        current.touch()
        (root / "20/ns/net").symlink_to(current)
        (root / "30/ns/net").touch()
        unit = "allscan-reimagined-m17-bridge@qa_m17.service"
        def process(pid):
            return lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=str(pid))
        assert recovery.m17_in_current_namespace(unit, 10, execute=process(20), proc_root=root)
        assert not recovery.m17_in_current_namespace(unit, 10, execute=process(30), proc_root=root)
        assert not recovery.m17_in_current_namespace(unit, 10, execute=process(99), proc_root=root)
        assert not recovery.m17_in_current_namespace("asr-dmr-admin-qa_dmr.service", 10, execute=process(20), proc_root=root)
    # Recovery must refresh volatile watcher inputs before the namespace-change gate.
    import inspect
    source = inspect.getsource(recovery.repair_main)
    assert source.index("refresh_watch_snapshots(profile)") < source.index("if args.restart_owned or changed:")
    assert '"try-restart", *units' in source
    assert 'for unit in recovery_units(profile)' not in source
    dmr = {"bridgeType": "dmr", "bridgeId": "qa_dmr", "services": ["asr-dmr-vocoder-qa_dmr.service", "asr-dmr-mmdvm-qa_dmr.service", "asr-dmr-analog-qa_dmr.service", "asr-dmr-admin-qa_dmr.service"]}
    assert recovery.expected_units(dmr) == dmr["services"]
    assert recovery.expected_units({**dmr, "services": ["unrelated.service"]}) == []
    m17 = {"bridgeType": "m17", "bridgeId": "qa_m17"}
    assert recovery.expected_units(m17) == ["allscan-reimagined-m17-bridge@qa_m17.service"]
    assert recovery.expected_units({**m17, "qualificationRequired": True}) == []
    assert recovery.expected_units({**m17, "qualificationRequired": True,
                                    "service": "allscan-reimagined-m17-bridge@qa_m17.service"}) == []
    digital = {"bridgeType": "p25", "bridgeId": "qa_p25", "services": [
        "asr-mqtt-qa_p25.service", "p25gateway-qa_p25.service", "mmdvm-bridge-qa_p25.service",
        "analog-bridge-qa_p25.service",
    ]}
    assert set(recovery.expected_units(digital)) == set(digital["services"])
    assert recovery.expected_units({**digital, "services": [*digital["services"], "unrelated.service"]}) == []
    for malformed in (
        {}, {"bridgeType": "p25", "bridgeId": "../bad", "services": []},
        {"bridgeType": "p25", "bridgeId": "qa_p25", "services": "bad"},
        {"bridgeType": "unknown", "bridgeId": "qa_test", "services": []},
    ):
        assert recovery.expected_units(malformed) == []
    with tempfile.TemporaryDirectory(prefix="asr-recovery-records-") as temporary:
        installations = Path(temporary)
        records = {
            "qa_dmr": dmr,
            "qa_m17": {**m17, "qualificationRequired": True},
            "qa_p25": digital,
        }
        for bridge_id, record in records.items():
            (installations / f"{bridge_id}.json").write_text(json.dumps(record))
        (installations / "bad;name.json").write_text(json.dumps(dmr))
        original = recovery.INSTALLATIONS
        recovery.INSTALLATIONS = installations
        try:
            units = recovery.owned_units()
        finally:
            recovery.INSTALLATIONS = original
        if os.geteuid() == 0:
            assert "asr-dmr-mmdvm-qa_dmr.service" in units
            assert "allscan-reimagined-m17-bridge@qa_m17.service" not in units
            assert not any("md380-emu-qa_p25" in unit for unit in units)
            assert set(digital["services"]).issubset(units)
        else:
            # Production records are root-owned. A developer-owned fixture must
            # exercise the recovery scanner's ownership rejection instead.
            assert units == []
        asr_config = installations / "asr"
        asr_config.mkdir()
        (asr_config / "config.json").write_text(json.dumps({
            "netBridgeMode": "p25", "bridges": [
                {"id": "qa_dmr", "mode": "dmr", "cardType": "dmr_net"},
                {"id": "qa_p25", "mode": "p25", "cardType": "p25_net"},
            ],
        }))
        original_owned = recovery.owned_units
        recovery.owned_units = lambda: [
            "asr-dmr-mmdvm-qa_dmr.service",
            "p25gateway-qa_p25.service",
        ]
        try:
            assert recovery.recovery_units(SimpleNamespace(asr_config=asr_config)) == [
                "p25gateway-qa_p25.service"
            ]
        finally:
            recovery.owned_units = original_owned


def test_adapter_allowlists(systemctl) -> None:
    allowed = (
        "asr-dmr-mmdvm-qa_dmr.service", "asr-dmr-admin-qa_dmr.service",
        "allscan-reimagined-m17-bridge@qa_m17.service",
        "p25gateway-qa_p25.service", "nxdngateway-qa_nxdn.service",
        "ysfgateway-qa_ysf.service", "mmdvm-bridge-qa_p25.service",
        "analog-bridge-qa_p25.service", "md380-emu-qa_p25.service",
        "asr-mqtt-qa_p25.service",
    )
    assert all(systemctl.SERVICE.fullmatch(unit) for unit in allowed)
    cmd = systemctl.batch_show_command(["show-batch", *allowed[:8]])
    assert cmd == ["/usr/bin/systemctl", "show", "--no-pager", "-p", "Id",
                   "-p", "ActiveState", "-p", "NRestarts",
                   "-p", "ActiveEnterTimestampMonotonic", "--", *allowed[:8]]
    assert systemctl.batch_show_command(["restart", allowed[0]]) is None
    for args in (["show-batch", allowed[0]], ["show-batch", *allowed[:9]],
                 ["show-batch", allowed[0], allowed[0]],
                 ["show-batch", allowed[0], "docker.service"],
                 ["show-batch", allowed[0], "--all"]):
        try:
            systemctl.batch_show_command(args)
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe batch accepted")

    assert not any(systemctl.SERVICE.fullmatch(unit) for unit in (
        "asterisk.service", "docker.service", "unrelated.service",
        "p25gateway-qa.service;id", "p25gateway-../qa.service",
        "allscan-reimagined-container-provisioning.service",
    ))


def main() -> int:
    # Runtime-source selection supports deployment architectures, not the
    # developer workstation's macOS arm64 value. Keep this host-independent
    # self-test on a representative supported target architecture.
    platform.machine = lambda: "x86_64"
    installer_source = (HERE / "asr-container-host-install.py").read_text(encoding="utf-8")
    compose_source = (HERE.parent / "docker-compose.yml").read_text(encoding="utf-8")
    layered_reapply = (HERE.parent / "docker/layered-reapply.sh").read_text(encoding="utf-8")
    # Docker Drop Client (#828): the web container reaches Asterisk over AMI with a fixed
    # command list; no wt-clients helper or extra sudo rule ships in the container.
    api_source = (HERE.parent / "server/asr-api.php").read_text(encoding="utf-8")
    assert (HERE.parent / "asr-api.php").read_text(encoding="utf-8") == api_source
    for fixed in ("'core show channels concise'", "'iax2 show channels'", "'rpt lstats ' . $node",
                  "'channel request hangup ' . $channel"):
        assert fixed in api_source, fixed
    assert "That client is no longer connected." in api_source
    assert "allscan_wt_clients" not in layered_reapply
    assert "/run/allscan-reimagined-bridge-control:/run/allscan-reimagined-bridge-control:ro" in compose_source
    assert "/run/allscan-reimagined-m17:/run/allscan-reimagined-m17:ro" in compose_source
    assert "layered-asr-state:/var/lib/allscan-reimagined" in compose_source
    assert "ASR_IMAGE" in compose_source and "ASR_UPDATE_MODE" in compose_source
    assert "allscan-reimagined-container-update@.service" in installer_source
    assert '"asr-container-updater.py", "asr-updater.py"' in installer_source
    assert "allscan-reimagined-tgif-user-session status node" in layered_reapply
    assert "allscan-reimagined-tgif-user-session login node" in layered_reapply
    assert "allscan-reimagined-tgif-user-session logout node" in layered_reapply
    assert "allscan-reimagined-tgif-user-session status [0-9]*" not in layered_reapply
    host_boundary = "if [ ! -S /run/allscan-reimagined-host/bridge-setup.sock ]; then"
    assert layered_reapply.index(host_boundary) < layered_reapply.index(
        "runtime_directory /run/allscan-reimagined-m17 root 755"
    ) < layered_reapply.index("\nfi\n", layered_reapply.index(host_boundary))
    assert 'if [ "$UPDATE_MODE" = "container" ] || [ -S /run/allscan-reimagined-host/bridge-setup.sock ]; then' in layered_reapply
    assert '$5 == path && $6 ~ /(^|,)ro(,|$)/' in layered_reapply
    m17_exec = "--proc-root {profile.host_proc} -- /usr/local/sbin/allscan-reimagined-m17-usrp-connector"
    assert m17_exec in installer_source
    assert "--user {SERVICE_USER} -- /usr/local/sbin/allscan-reimagined-m17-usrp-connector" not in installer_source
    assert "ProtectHome=read-only\nProtectSystem=strict\nBindReadOnlyPaths={profile.asterisk_config}" in installer_source
    assert 'm17_audit_directory = Path("/var/log/allscan-reimagined/m17")' in installer_source
    assert '"asr-m17-hosts-update.py"' in installer_source
    assert '--m17-catalog-file' in installer_source
    assert '"--offline-catalog"' in installer_source
    assert "ReadWritePaths=/run/allscan-reimagined-m17 /var/log/allscan-reimagined /var/lib/allscan-reimagined/m17" in installer_source
    assert 'watch_prefix = "+"' in installer_source
    assert "ExecStart={watch_prefix}{watch_command}" in installer_source
    assert "Group={watch_group}" in installer_source
    assert "SupplementaryGroups={SERVICE_USER}" in installer_source
    assert "RuntimeDirectoryMode=2750" in installer_source
    assert "RuntimeDirectoryPreserve=yes" in installer_source
    m17_runtime = ("RuntimeDirectory=allscan-reimagined-m17 asr-standalone-admin/%i\nRuntimeDirectoryMode=0755\n"
                   "RuntimeDirectoryPreserve=yes\nStateDirectory=asr-kick-filter/%i")
    assert m17_runtime in installer_source
    assert "allscan-reimagined-m17-hosts-update.timer" in installer_source
    backend = load("asr_container_test_backend", "asr-provisioning-backend.py")
    detect = load("asr_container_test_detect", "asr-provisioning-detect.py")
    broker = load("asr_container_test_broker", "asr-container-host-broker.py")
    asterisk = load("asr_container_test_asterisk", "asr-container-asterisk.py")
    recovery = load("asr_container_test_recovery", "asr-container-bridge-recovery.py")
    systemctl = load("asr_container_test_systemctl", "asr-container-systemctl.py")
    digital = load("asr_container_test_digital", "asr-bridge-setup-digital.py")
    dmr_planner = load("asr_container_test_dmr", "asr-bridge-setup-dmr.py")
    zello_installer = load("asr_container_test_zello_installer", "asr-bridge-setup-zello-install.py")
    zello_compose = zello_installer.compose_yaml({
        "resources": {"root": "/var/lib/asr-zello", "stockWeb": "/var/www/html/allscan"},
        "ports": {"usrp_rx": 63001, "usrp_tx": 63002},
        "settings": {"zello_to_asl_gain_db": 4, "asl_to_zello_gain_db": -6},
    })
    assert 'ASR_ZELLO_TO_ASL_GAIN_DB: "4"' in zello_compose
    assert 'ASR_ASL_TO_ZELLO_GAIN_DB: "-6"' in zello_compose
    assert 'USRP_GAIN_RX_DB: "-6"' in zello_compose
    assert 'USRP_GAIN_TX_DB: "4"' in zello_compose

    host_installer = load("asr_container_test_host_installer", "asr-container-host-install.py")
    renderer = load("asr_container_test_renderer", "asr-bridge-setup-digital-render.py")
    setup_client = load("asr_container_test_setup_client", "asr-container-host-client.py")
    control_client = load("asr_container_test_control_client", "asr-container-host-control-client.py")
    assert control_client.NAMES["allscan-reimagined-service-status"] == "service-status"
    test_detection(detect)
    test_profile_and_mapping(backend)
    test_discovery(backend)
    test_active_profile(backend)
    test_read_profile_snapshot(backend, asterisk)
    test_broker(broker)
    test_host_broker_read_validation(broker)
    test_broker_response_transport()
    test_asterisk_adapter(asterisk)
    standard_link = load("asr_container_test_standard_link", "asr-container-standard-link.py")
    test_standard_link(standard_link)
    test_standard_link_recovery(standard_link)
    assert control_client.NAMES["allscan-reimagined-fixed-bridge-recovery"] == "standard-link"
    assert {"asr-container-standard-link.py", "asr-fixed-bridge-recovery.py"} <= set(host_installer.HOST_FILES)
    test_payload_validators(digital, dmr_planner)
    unit = host_installer.dmr_net_watcher_unit(SimpleNamespace(asr_config=Path('/var/lib/docker/volumes/test/_data')))
    assert 'BindReadOnlyPaths=/var/lib/docker/volumes/test/_data:/etc/allscan-reimagined' in unit
    assert '/urf/' not in unit and ':/var/log/mmdvm' not in unit
    assert 'StartLimitIntervalSec=60' in unit and 'StartLimitBurst=5' in unit
    assert 'ProtectSystem=strict' in unit and 'RuntimeDirectoryPreserve=yes' in unit
    assert 'asr-bridge-control.py' in host_installer.CONTROL_FILES
    test_mqtt_secrets_metadata_migration(host_installer)
    test_mosquitto_credential_metadata_migration(host_installer)
    test_ysf_net_startup_migration(host_installer)
    test_managed_m17_bind_migration(host_installer)
    test_zello_relay_startup_reset(zello_installer)
    test_zello_audio_meter_runtime(zello_installer)
    test_zello_qualified_runtime(zello_installer)
    test_p25_no_emulator_topology(digital, renderer)
    test_client_error_forwarding(setup_client, control_client)
    update_client = load("asr_container_test_update_client", "asr-container-update-client.py")
    test_client_lost_mutating_response(setup_client, control_client, update_client)
    test_pinned_update_offer(broker, update_client)

    test_recovery(recovery)
    test_adapter_allowlists(systemctl)
    print("container provisioning self-test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
