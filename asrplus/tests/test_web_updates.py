#!/usr/bin/env python3
"""ASRPlus rolling updates page and its API, with a stub ASR sign-in and a fake helper.

Run: python3 asrplus/tests/test_web_updates.py
"""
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
import unittest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
STUB = Path(__file__).resolve().parent / "test_web_stub_asr.php"
PHP = shutil.which("php")
NETWORK = {"schema": 1, "networkId": "test-net", "name": "Test Network", "hubs": [
    {"id": "hub-a", "node": "2001", "label": "Hub A", "controller": True},
    {"id": "hub-b", "node": "2002", "label": "Hub B"}]}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(PHP, "php is not installed")
class WebUpdatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asrplus-updates-test-"))
        (cls.tmp / "asrplus-network.json").write_text(json.dumps(NETWORK))
        cls.log = cls.tmp / "request.json"
        cls.helper = cls.tmp / "asrplus-update-manager"
        cls.helper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "assert sys.argv[1:] == ['--web']\n"
            "request = json.loads(sys.stdin.read())\n"
            f"open({str(cls.log)!r}, 'w').write(json.dumps(request))\n"
            "print(json.dumps({'ok': True, 'enabled': False, 'nodes': [], 'run': None}))\n")
        cls.helper.chmod(0o755)
        cls.port = free_port()
        env = os.environ | {"ASRPLUS_ASR_COMMON": str(STUB), "ASRPLUS_NETWORK_PATH": str(cls.tmp / "asrplus-network.json"),
                            "ASRPLUS_UPDATES_HELPER": str(cls.helper), "ASRPLUS_CONTROL_NO_SUDO": "1",
                            "ASRPLUS_CACHE_DIR": str(cls.tmp)}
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

    def setUp(self):
        self.log.unlink(missing_ok=True)

    def request(self, path, user="admin", method="GET", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = {"Host": f"127.0.0.1:{self.port}"} | ({"Cookie": f"stub_user={user}"} if user else {})
        connection.request(method, path, body=body, headers=all_headers | (headers or {}))
        response = connection.getresponse()
        data = response.read().decode()
        connection.close()
        return response.status, data

    def post(self, payload, origin=True, requested=True, user="admin"):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        code, data = self.request("/updates/api.php", user, "POST", json.dumps(payload), headers)
        return code, json.loads(data)

    def test_php_syntax(self):
        for path in sorted((WEB / "updates").glob("*.php")):
            result = subprocess.run([PHP, "-l", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_only_administrators(self):
        for user in (None, "readonly", "modify"):
            code, data = self.request("/updates/api.php", user)
            self.assertEqual(code, 403, user)
            code, page = self.request("/updates/", user)
            self.assertEqual(code, 403, user)
            self.assertNotIn("updates.js", page)
        self.assertFalse(self.log.exists())

    def test_page_and_overview_for_admin(self):
        code, page = self.request("/updates/")
        self.assertEqual(code, 200)
        self.assertIn("Test Network Update all nodes", page)
        self.assertIn("updates.js", page)
        code, data = self.request("/updates/api.php")
        self.assertEqual((code, json.loads(data)["ok"]), (200, True))
        self.assertEqual(json.loads(self.log.read_text()), {"action": "overview"})
        code, page = self.request("/index.php")
        self.assertIn('href="updates/"', page)

    def test_actions_go_to_the_helper_with_the_actor(self):
        code, data = self.post({"action": "order", "order": ["hub-b", "hub-a"]})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(self.log.read_text()),
                         {"action": "order", "order": ["hub-b", "hub-a"], "actor": "testeradmin"})

    def test_cross_site_and_unknown_requests_are_refused(self):
        self.assertEqual(self.post({"action": "start"}, origin=False)[0], 403)
        self.assertEqual(self.post({"action": "start"}, requested=False)[0], 403)
        self.assertEqual(self.post({"action": "rm"})[0], 400)
        self.assertEqual(self.post({"action": "start", "actor": "someone-else"})[0], 400)
        self.assertEqual(self.post({"action": "start", "path": "/tmp/x"})[0], 400)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
