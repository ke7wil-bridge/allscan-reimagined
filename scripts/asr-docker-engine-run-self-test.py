#!/usr/bin/env python3
"""docker_engine_run answers the broker's fixed Docker calls exactly like the CLI.

Runs against a fake Engine API on a temporary Unix socket; no Docker needed.
"""
import importlib.util
import json
import os
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("asr_backend_engine", Path(__file__).with_name("asr-provisioning-backend.py"))
backend = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = backend
spec.loader.exec_module(backend)

A, B = "a" * 64, "b" * 64
EXEC = "e" * 64
CONTAINERS = {
    A: {"Id": A, "Name": "/web", "State": {"Running": True}, "Mounts": []},
    B: {"Id": B, "Name": "/asterisk", "State": {"Running": True}, "Mounts": []},
}


class Engine(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    log_message = lambda *args: None
    calls: list = []
    exec_result = (0, b"out\r\nline\n", b"warn\n")
    exec_delay = 0.0

    def address_string(self):
        return "engine"

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        size = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(size)) if size else None

    def do_GET(self):
        Engine.calls.append(("GET", self.path, None))
        if self.path.startswith("/containers/json?"):
            assert "status" in self.path and "running" in self.path
            return self.reply(200, [{"Id": A, "Names": ["/web"]}, {"Id": B, "Names": ["/asterisk", "/x/link"]}])
        if self.path.startswith("/containers/") and self.path.endswith("/json"):
            key = self.path.split("/")[2]
            row = CONTAINERS.get(key) or next((r for r in CONTAINERS.values() if r["Name"] == "/" + key), None)
            return self.reply(200, row) if row else self.reply(404, {"message": f"No such container: {key}"})
        if self.path == f"/exec/{EXEC}/json":
            return self.reply(200, {"ExitCode": Engine.exec_result[0], "Running": False})
        self.reply(404, {"message": "unexpected"})

    def do_POST(self):
        body = self.body()
        Engine.calls.append(("POST", self.path, body))
        if self.path.endswith("/exec") and self.path.startswith("/containers/"):
            target = self.path.split("/")[2]
            if target == "stopped":
                return self.reply(409, {"message": "container stopped is not running"})
            return self.reply(201, {"Id": EXEC})
        if self.path == f"/exec/{EXEC}/start":
            time.sleep(Engine.exec_delay)
            _code, out, err = Engine.exec_result
            payload = b"".join(bytes([kind, 0, 0, 0]) + struct.pack(">I", len(data)) + data
                               for kind, data in ((1, out), (2, err)) if data)
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.docker.multiplexed-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
            self.close_connection = True
            return
        self.reply(404, {"message": "unexpected"})


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class EngineRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.sock = os.path.join(cls.dir, "docker.sock")
        cls.server = Server(cls.sock, Engine)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Engine.calls = []
        Engine.exec_result = (0, b"out\r\nline\n", b"warn\n")
        Engine.exec_delay = 0.0
        patches = [mock.patch.object(backend, "DOCKER_SOCKET", self.sock),
                   mock.patch.dict(os.environ, {"HOME": self.dir}),
                   mock.patch.object(backend.subprocess, "run", side_effect=AssertionError("CLI used"))]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        for name in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG"):
            os.environ.pop(name, None)

    def run_(self, argv, **kwargs):
        return backend.docker_engine_run(argv, capture_output=True, text=True, check=False, **kwargs)

    def test_running_inventory_matches_cli_format(self):
        result = self.run_(backend.PS_ARGV)
        self.assertEqual((result.returncode, result.stdout), (0, f"{A} web\n{B} asterisk,x/link\n"))

    def test_inspect_by_type_and_partial_failure(self):
        result = self.run_(["docker", "inspect", "--type", "container", A, B])
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), [CONTAINERS[A], CONTAINERS[B]])
        result = self.run_(["docker", "inspect", "--type", "container", A, "f" * 64])
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), [CONTAINERS[A]])
        self.assertIn("No such container", result.stderr)

    def test_exec_exit_status_streams_and_text_mode(self):
        result = self.run_(["/usr/bin/docker", "exec", B, "/usr/sbin/asterisk", "-rx", "rpt lstats 641890"], timeout=5)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "out\nline\n", "warn\n"))
        create = Engine.calls[0]
        self.assertEqual(create[:2], ("POST", f"/containers/{B}/exec"))
        self.assertEqual(create[2], {"Cmd": ["/usr/sbin/asterisk", "-rx", "rpt lstats 641890"], "AttachStdin": False,
                                     "AttachStdout": True, "AttachStderr": True, "Tty": False})
        Engine.exec_result = (3, b"", b"")
        self.assertEqual(self.run_(["docker", "exec", "asterisk", "sh", "-c", "exit 3"]).returncode, 3)
        raw = backend.docker_engine_run(["docker", "exec", B, "true"], capture_output=True)
        self.assertEqual(raw.stdout, b"")

    def test_exec_on_stopped_container_fails_like_cli(self):
        result = self.run_(["docker", "exec", "stopped", "true"])
        self.assertEqual(result.returncode, 1)
        self.assertIn("is not running", result.stderr)

    def test_timeout_raises_once_without_retry(self):
        Engine.exec_delay = 1.0
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            self.run_(["docker", "exec", B, "sleep", "9"], timeout=0.3)
        self.assertEqual((caught.exception.cmd, caught.exception.timeout), (["docker", "exec", B, "sleep", "9"], 0.3))
        self.assertEqual(sum(1 for c in Engine.calls if c[1].endswith("/start")), 1)

    def test_daemon_unreachable_is_exit_one(self):
        with mock.patch.object(backend, "DOCKER_SOCKET", os.path.join(self.dir, "missing.sock")):
            result = self.run_(backend.PS_ARGV)
        self.assertEqual((result.returncode, result.stdout), (1, ""))

    def test_everything_else_still_runs_the_cli(self):
        sentinel = subprocess.CompletedProcess([], 0, "", "")
        for argv, kwargs in ((["docker", "inspect", "web"], {}),
                             (["docker", "ps", "--filter", "status=running", "--format", "{{.Names}}"], {}),
                             (["docker", "exec", "-i", B, "cat"], {}),
                             (["docker", "restart", "asterisk"], {}),
                             (backend.PS_ARGV, {"check": True}),
                             (backend.PS_ARGV, {"stdout": subprocess.DEVNULL})):
            with mock.patch.object(backend.subprocess, "run", return_value=sentinel) as cli:
                if "stdout" in kwargs:
                    self.assertIs(backend.docker_engine_run(argv, **kwargs), sentinel)
                else:
                    self.assertIs(backend.docker_engine_run(argv, capture_output=True, text=True, **kwargs), sentinel)
                cli.assert_called_once()
        self.assertEqual(Engine.calls, [])

    def test_non_default_client_configuration_uses_cli(self):
        sentinel = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(backend.subprocess, "run", return_value=sentinel) as cli, \
                mock.patch.dict(os.environ, {"DOCKER_HOST": "tcp://elsewhere:2375"}):
            self.assertIs(self.run_(backend.PS_ARGV), sentinel)
        config = Path(self.dir) / ".docker" / "config.json"
        config.parent.mkdir(exist_ok=True)
        try:
            for content, uses_cli in (('{"currentContext":"remote"}', True), ("not json", True),
                                      ('{"currentContext":"default"}', False), ('{"auths":{}}', False)):
                config.write_text(content)
                with mock.patch.object(backend.subprocess, "run", return_value=sentinel) as cli:
                    result = self.run_(backend.PS_ARGV)
                self.assertEqual(result is sentinel, uses_cli, content)
        finally:
            config.unlink()

    def test_read_profile_validation_is_unchanged_over_engine(self):
        # The real validator still rejects an ambiguous inventory read over the API.
        profile = mock.Mock(web_container="web", asterisk_container="asterisk")
        with self.assertRaises(backend.BackendError):
            backend.validate_read_profile(profile, backend.docker_engine_run)


if __name__ == "__main__":
    unittest.main()
