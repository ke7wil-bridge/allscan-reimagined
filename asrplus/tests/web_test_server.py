"""Shared scaffolding for ASRPlus web page tests: serves asrplus/web with
`php -S` behind the stub ASR sign-in, with a test network."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
STUB = Path(__file__).resolve().parent / "test_web_stub_asr.php"
PHP = shutil.which("php")
NETWORK = {"schema": 1, "networkId": "test-net", "name": "Test Network", "hubs": [
    {"id": "hub-a", "node": "2001", "label": "Hub A", "controller": True}]}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class WebServerMixin:
    """setUpClass/tearDownClass start and stop the page server; extra_env()
    adds variables (paths to fake helpers) for a test class."""

    @classmethod
    def extra_env(cls) -> dict[str, str]:
        return {}

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asrplus-web-test-"))
        (cls.tmp / "network.json").write_text(json.dumps(NETWORK))
        cls.port = free_port()
        env = os.environ | {"ASRPLUS_ASR_COMMON": str(STUB), "ASRPLUS_NETWORK_PATH": str(cls.tmp / "network.json"),
                            "ASRPLUS_CACHE_DIR": str(cls.tmp)} | cls.extra_env()
        cls.server = subprocess.Popen([PHP, "-S", f"127.0.0.1:{cls.port}", "-t", str(WEB)], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.server.terminate()
        cls.server.wait(5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def request(self, path, user="admin"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}"} | ({"Cookie": f"stub_user={user}"} if user else {})
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        data = response.read().decode()
        connection.close()
        return response.status, data
