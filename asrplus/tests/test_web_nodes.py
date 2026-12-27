#!/usr/bin/env python3
"""ASRPlus Nodes and Join pages and their API, with a stub ASR sign-in and a fake helper.

Run: python3 asrplus/tests/test_web_nodes.py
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
class WebNodesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asrplus-nodes-test-"))
        cls.net = cls.tmp / "asrplus-network.json"
        cls.net.write_text(json.dumps(NETWORK))
        cls.log = cls.tmp / "request.json"
        cls.helper = cls.tmp / "asrplus-nodes"
        cls.helper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "assert sys.argv[1:] == ['--web']\n"
            "request = json.loads(sys.stdin.read())\n"
            f"open({str(cls.log)!r}, 'w').write(json.dumps(request))\n"
            "print(json.dumps({'ok': True, 'role': 'controller', 'members': [], 'pending': []}))\n")
        cls.helper.chmod(0o755)
        cls.port = free_port()
        env = os.environ | {"ASRPLUS_ASR_COMMON": str(STUB), "ASRPLUS_NETWORK_PATH": str(cls.net),
                            "ASRPLUS_NODES_HELPER": str(cls.helper), "ASRPLUS_CONTROL_NO_SUDO": "1",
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
        self.net.write_text(json.dumps(NETWORK))

    def request(self, path, user="admin", method="GET", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = {"Host": f"127.0.0.1:{self.port}"} | ({"Cookie": f"stub_user={user}"} if user else {})
        connection.request(method, path, body=body, headers=all_headers | (headers or {}))
        response = connection.getresponse()
        data = response.read().decode()
        headers = dict(response.getheaders())
        connection.close()
        return response.status, data, headers

    def post(self, payload, origin=True, requested=True, user="admin", raw=None):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        code, data, _ = self.request("/nodes/api.php", user, "POST", raw if raw is not None else json.dumps(payload), headers)
        return code, json.loads(data)

    def test_php_syntax(self):
        for folder in ("nodes", "join"):
            for path in sorted((WEB / folder).glob("*.php")):
                result = subprocess.run([PHP, "-l", str(path)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_only_administrators(self):
        for user in (None, "readonly", "modify"):
            self.assertEqual(self.request("/nodes/api.php", user)[0], 403, user)
            self.assertEqual(self.post({"action": "dismiss", "id": "x"}, user=user)[0], 403, user)
            for page in ("/nodes/", "/join/"):
                code, text, _ = self.request(page, user)
                self.assertEqual(code, 403, (user, page))
                self.assertNotIn("nodes.js", text)
                self.assertNotIn("join.js", text)
        self.assertFalse(self.log.exists())

    def test_master_page_and_join_page(self):
        code, page, _ = self.request("/nodes/")
        self.assertEqual(code, 200)
        self.assertIn("nodes.js", page)
        self.assertIn('id="approve-title"', page)
        code, page, _ = self.request("/join/")
        self.assertEqual(code, 200)  # shown to an administrator, but the helper refuses on a master
        self.assertIn("join.js", page)
        self.assertEqual(self.request("/nodes/api.php")[0], 200)
        self.assertEqual(json.loads(self.log.read_text()), {"action": "overview"})

    def test_a_node_that_is_not_set_up_gets_the_join_page(self):
        self.net.unlink()
        code, _, headers = self.request("/nodes/")
        self.assertEqual(code, 302)
        self.assertEqual(headers.get("Location"), "../join/")
        code, page, _ = self.request("/join/")
        self.assertEqual(code, 200)
        self.assertIn("join.js", page)
        self.assertIn("Join this network", page)
        code, page, _ = self.request("/join/", "readonly")
        self.assertEqual(code, 403)

    def test_actions_go_to_the_helper_with_the_actor_only(self):
        code, data = self.post({"action": "approve", "id": "0123456789abcdef", "fingerprint": "SHA256:abc"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(self.log.read_text()),
                         {"action": "approve", "id": "0123456789abcdef", "fingerprint": "SHA256:abc", "actor": "testeradmin"})
        code, _ = self.post({"action": "join-start", "node": "2001", "address": "10.0.0.2", "allowBridgeControl": True})
        self.assertEqual(code, 200)
        self.assertIs(json.loads(self.log.read_text())["allowBridgeControl"], True)

    def test_cross_site_and_malformed_requests_are_refused(self):
        self.assertEqual(self.post({"action": "dismiss", "id": "x"}, origin=False)[0], 403)
        self.assertEqual(self.post({"action": "dismiss", "id": "x"}, requested=False)[0], 403)
        self.assertEqual(self.post({"action": "overview"})[0], 400)  # only GET reads
        self.assertEqual(self.post({"action": "rm"})[0], 400)
        self.assertEqual(self.post({"action": "dismiss", "actor": "someone-else"})[0], 400)
        self.assertEqual(self.post({"action": "dismiss", "path": "/etc/passwd"})[0], 400)
        self.assertEqual(self.post({"action": "join-start", "allowBridgeControl": "yes"})[0], 400)
        self.assertEqual(self.post({"action": "remove", "node": 2001})[0], 400)
        self.assertEqual(self.post(None, raw="[1]")[0], 400)
        self.assertEqual(self.post(None, raw="x" * 9000)[0], 400)
        code, _, _ = self.request("/nodes/api.php", "admin", "PUT", "{}")
        self.assertEqual(code, 405)
        self.assertFalse(self.log.exists())

    def test_menu_entry_shows_when_the_page_is_installed(self):
        code, page, _ = self.request("/index.php")
        self.assertIn('aria-controls="menu-group-nodes"', page)
        self.assertIn('href="nodes/#approve"', page)


if __name__ == "__main__":
    unittest.main()
