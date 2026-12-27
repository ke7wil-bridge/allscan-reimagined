"""Offline tests for the ASRPlus web dashboard (asrplus/web).

Runs the PHP pages under `php -S` with a stand-in for ASR's sign-in
(test_web_stub_asr.php), a fake network file, a fake status file and a fake
control helper. Uses documentation node numbers only.
"""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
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

# Nothing from a private deployment may appear in the public dashboard.
FORBIDDEN_ANY_CASE = [
    "netoholics", "masterhub", "master hub", "kentucky", "texas", "arizona", "phoenix",
    "passkey", "asrplus-token", "asr-update", "update manager", "cron",
    "global ban", "global-ban", "native-api", "ke7wil", "st-asl", "favorites-update",
    "texas-hub", "kentucky-hub", "arizona-hub", "uk-hub", "asrplus-link-results", "asrplus-command-history", "asrplus-cron-control",
]
FORBIDDEN_WORDS = re.compile(r"\b(?:KY1|KY2|AZ|UK|TX Hub|TX hub|Ky1|Ky2)\b")
FORBIDDEN_NODES = re.compile(
    r"(?<![0-9])(?:674982|674980|641894|674985|674984|674981|53430|641890|641893|62312[1-3])(?![0-9])")


def network(**hub_b):
    return {
        "schema": 1, "networkId": "test-net", "name": "Test Network",
        "hubs": [
            {"id": "hub-a", "node": "2001", "label": "Hub A", "controller": True},
            {"id": "hub-b", "node": "2002", "label": "Hub B", **hub_b},
        ],
    }


def status(generated=None):
    now = int(time.time()) if generated is None else generated
    def connection(node, label, mode="Transceive", direction="OUT"):
        return {"node": node, "label": label, "received": "00:00:12", "direction": direction,
                "connected": "1:02:03", "mode": mode, "keyed": False}
    return {
        "ok": True, "generatedEpoch": now, "asrplusVersion": "0.2.0",
        "hubs": [
            {"id": "hub-b", "name": "status name b", "node": "2002", "local": False, "available": True,
             "asrplusVersion": "0.1.0",
             "stale": False, "txState": "idle", "txLabel": "Idle", "statusGeneratedEpoch": now,
             "talkerDataAvailable": True, "controlsAvailable": True, "admissionCapacity": {"available": True},
             "capacity": 75, "connections": [connection("2001", "Hub A", direction="IN")], "talkers": []},
            {"id": "hub-a", "name": "status name a", "node": "2001", "local": True, "available": True,
             "stale": False, "txState": "idle", "txLabel": "Idle", "statusGeneratedEpoch": now,
             "talkerDataAvailable": True, "controlsAvailable": True,
             "connections": [connection("2002", "Hub B"), connection("1999", "Net Bridge", "Monitor"),
                             connection("N0CALL", "IaxRpt / Web Transceiver client", "IAX", "IN")],
             "talkers": []},
            {"id": "other-hub", "name": "Not in this network", "node": "2003", "available": True,
             "stale": False, "connections": []},
        ],
        "talkers": [
            {"current": False, "callsign": "N0CALL", "source": "AllStar", "node": "1999",
             "hubId": "hub-a", "heardOn": "status name a", "eventEpoch": now - 60, "duration": "00:15"},
            {"current": False, "callsign": "N0HIDE", "source": "AllStar", "node": "1999",
             "hubId": "other-hub", "eventEpoch": now - 90, "duration": "00:05"},
        ],
        "telemetry": {"aggregatedEpochMs": now * 1000},
    }


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(PHP, "php is not installed")
class WebDashboardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="asrplus-web-test-"))
        cls.network_path = cls.tmp / "asrplus-network.json"
        cls.status_path = cls.tmp / "asrplus-status.json"
        cls.request_log = cls.tmp / "control-request.json"
        cls.helper = cls.tmp / "asrplus-control"
        cls.helper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "request = json.loads(sys.stdin.read())\n"
            f"open({str(cls.request_log)!r}, 'w').write(json.dumps(request))\n"
            "print(json.dumps({'ok': True, 'queued': True, 'id': 'a' * 32,"
            " 'message': 'Connect command queued; awaiting confirmed link state.', 'extra': 'dropped'}))\n")
        cls.helper.chmod(0o755)
        cls.bans_log = cls.tmp / "bans-request.json"
        cls.bans_helper = cls.tmp / "asrplus-bans"
        cls.bans_helper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"open({str(cls.bans_log)!r}, 'w').write(json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
            "print(json.dumps({'ok': True, 'on': False, 'bans': [], 'nodes': [], 'durations': {}}))\n")
        cls.bans_helper.chmod(0o755)
        cls.schedules_log = cls.tmp / "schedules-request.json"
        cls.schedules_helper = cls.tmp / "asrplus-schedules"
        cls.schedules_helper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"open({str(cls.schedules_log)!r}, 'w').write(json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
            "print(json.dumps({'ok': True, 'on': False, 'nodes': []}))\n")
        cls.schedules_helper.chmod(0o755)
        cls.alerts_log = cls.tmp / "alerts-request.json"
        cls.alerts_helper = cls.tmp / "asrplus-alerts"
        cls.alerts_helper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            f"open({str(cls.alerts_log)!r}, 'w').write(json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
            "print(json.dumps({'ok': True, 'on': False, 'channels': [], 'active': [], 'history': []}))\n")
        cls.alerts_helper.chmod(0o755)
        cls.port = free_port()
        env = os.environ | {
            "ASRPLUS_ASR_COMMON": str(STUB),
            "ASRPLUS_NETWORK_PATH": str(cls.network_path),
            "ASRPLUS_STATUS_PATH": str(cls.status_path),
            "ASRPLUS_CONTROL_HELPER": str(cls.helper),
            "ASRPLUS_BANS_HELPER": str(cls.bans_helper),
            "ASRPLUS_ALERTS_HELPER": str(cls.alerts_helper),
            "ASRPLUS_SCHEDULES_HELPER": str(cls.schedules_helper),
            "ASRPLUS_CONTROL_NO_SUDO": "1",
            "ASRPLUS_CACHE_DIR": str(cls.tmp),
        }
        cls.server = subprocess.Popen(
            [PHP, "-S", f"127.0.0.1:{cls.port}", "-t", str(WEB)], env=env,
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
        self.network_path.write_text(json.dumps(network()))
        self.status_path.write_text(json.dumps(status()))
        self.request_log.unlink(missing_ok=True)

    def request(self, path, user="admin", method="GET", body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = {"Host": f"127.0.0.1:{self.port}"}
        if user:
            all_headers["Cookie"] = f"stub_user={user}"
        all_headers.update(headers or {})
        connection.request(method, path, body=body, headers=all_headers)
        response = connection.getresponse()
        data = response.read().decode()
        connection.close()
        return response.status, dict(response.getheaders()), data

    def post(self, payload, user="admin", origin=True, requested=True):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        code, _, data = self.request("/api.php", user, "POST", json.dumps(payload), headers)
        return code, json.loads(data)

    # -- static checks -------------------------------------------------------
    def test_php_syntax(self):
        for path in sorted(WEB.glob("*.php")) + [STUB]:
            result = subprocess.run([PHP, "-l", str(path)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, f"{path.name}: {result.stdout}{result.stderr}")

    def test_no_private_network_details(self):
        for path in sorted(p for p in WEB.rglob("*") if p.is_file()):
            text = path.read_text(encoding="utf-8")
            lower = text.lower()
            for word in FORBIDDEN_ANY_CASE:
                self.assertFalse(word in lower, f"{word!r} in {path.name}")
            self.assertIsNone(FORBIDDEN_WORDS.search(text), f"hub abbreviation in {path.name}")
            self.assertIsNone(FORBIDDEN_NODES.search(text), f"private node number in {path.name}")

    def test_sudoers_allows_only_the_control_helper(self):
        lines = [line for line in (WEB / "asrplus-web.sudoers").read_text().splitlines()
                 if line.strip() and not line.startswith("#")]
        self.assertEqual(lines, ['www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-control ""',
                                 'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-update-manager --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-capacity --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-bans --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-schedules --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-alerts --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-branding --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-fast --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-nodes --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-dtmf --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-assist --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-favorites --web',
                             'www-data ALL=(root) NOPASSWD: /usr/local/sbin/asrplus-backups --web'])

    # -- sign-in -------------------------------------------------------------
    def test_anonymous_and_non_admin_are_refused(self):
        for user in (None, "readonly", "modify"):
            code, _, data = self.request("/api.php", user)
            self.assertEqual(code, 403, user)
            self.assertNotIn("Hub A", data)
            code, _, page = self.request("/index.php", user)
            self.assertEqual(code, 403, user)
            self.assertIn("Sign in needed", page)
            self.assertNotIn("asrplus.js", page)
        code, _, data = self.request("/api.php", None)
        self.assertTrue(json.loads(data)["signIn"])
        for page in ("/node-info.php?node=2001", "/network-graph.php?node=2001"):
            self.assertEqual(self.request(page, None)[0], 403)
        self.assertEqual(self.post({"hub": "hub-a", "action": "connect", "node": "1999"}, None)[0], 403)
        self.assertFalse(self.request_log.exists())

    def bans_post(self, payload, user="admin", requested=True):
        headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"}
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        code, _, data = self.request("/bans/api.php", user, "POST", json.dumps(payload), headers)
        return code, json.loads(data)

    def test_bans_page_and_api_need_an_administrator(self):
        self.bans_log.unlink(missing_ok=True)
        for user in (None, "readonly", "modify"):
            self.assertEqual(self.request("/bans/api.php", user)[0], 403, user)
            code, _, page = self.request("/bans/index.php", user)
            self.assertEqual(code, 403, user)
            self.assertNotIn("bans.js", page)
            self.assertEqual(self.bans_post({"action": "save", "on": True}, user)[0], 403, user)
        self.assertFalse(self.bans_log.exists())
        code, _, page = self.request("/bans/index.php", "admin")
        self.assertEqual(code, 200)
        self.assertIn("bans.js", page)

    def test_bans_api_checks_requests_before_the_helper_runs(self):
        self.bans_log.unlink(missing_ok=True)
        for bad in ({"action": "wipe"}, {"action": "ban", "extra": 1}, ["ban"], {"action": "save"} | {"x" * 5000: 1}):
            self.assertEqual(self.bans_post(bad)[0], 400, bad)
        self.assertEqual(self.bans_post({"action": "save", "on": True}, requested=False)[0], 403)
        self.assertFalse(self.bans_log.exists())
        code, data = self.bans_post({"action": "ban", "kind": "callsign", "value": "N0CALL", "duration": "1h"})
        self.assertEqual(code, 200, data)
        arguments, request = json.loads(self.bans_log.read_text())
        self.assertEqual(arguments, ["--web"])
        self.assertEqual(json.loads(request)["actor"], "testeradmin")

    def schedules_post(self, payload, user="admin", requested=True):
        headers = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"}
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        code, _, data = self.request("/schedules/api.php", user, "POST", json.dumps(payload), headers)
        return code, json.loads(data)

    def test_schedules_page_and_api_need_an_administrator_and_check_requests(self):
        self.schedules_log.unlink(missing_ok=True)
        for user in (None, "readonly", "modify"):
            self.assertEqual(self.request("/schedules/api.php", user)[0], 403, user)
            code, _, page = self.request("/schedules/index.php", user)
            self.assertEqual(code, 403, user)
            self.assertNotIn("schedules.js", page)
            self.assertEqual(self.schedules_post({"action": "save", "on": True}, user)[0], 403, user)
        for bad in ({"action": "wipe"}, {"action": "act", "extra": 1}, ["act"], {"action": "save"} | {"x" * 5000: 1}):
            self.assertEqual(self.schedules_post(bad)[0], 400, bad)
        self.assertEqual(self.schedules_post({"action": "save", "on": True}, requested=False)[0], 403)
        self.assertFalse(self.schedules_log.exists())
        code, _, page = self.request("/schedules/index.php", "admin")
        self.assertEqual(code, 200)
        self.assertIn("schedules.js", page)
        code, data = self.schedules_post({"action": "act", "node": "hub-b", "kind": "schedule", "name": "net", "op": "pause"})
        self.assertEqual(code, 200, data)
        arguments, request = json.loads(self.schedules_log.read_text())
        self.assertEqual(arguments, ["--web"])
        self.assertEqual(json.loads(request)["actor"], "testeradmin")

    def alerts_post(self, payload, user="admin", requested=True, origin=None):
        headers = {"Content-Type": "application/json", "Origin": origin or f"http://127.0.0.1:{self.port}"}
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        code, _, data = self.request("/alerts/api.php", user, "POST", json.dumps(payload), headers)
        return code, json.loads(data)

    def test_alerts_page_and_api_need_an_administrator(self):
        self.alerts_log.unlink(missing_ok=True)
        for user in (None, "readonly", "modify"):
            self.assertEqual(self.request("/alerts/api.php", user)[0], 403, user)
            code, _, page = self.request("/alerts/index.php", user)
            self.assertEqual(code, 403, user)
            self.assertNotIn("alerts.js", page)
            self.assertEqual(self.alerts_post({"action": "test"}, user)[0], 403, user)
        self.assertFalse(self.alerts_log.exists())
        code, _, page = self.request("/alerts/index.php", "admin")
        self.assertEqual(code, 200)
        self.assertIn("alerts.js", page)

    def test_alerts_api_checks_requests_before_the_helper_runs(self):
        self.alerts_log.unlink(missing_ok=True)
        for bad in ({"action": "check"}, {"action": "save", "actor": "x"}, ["test"],
                    {"action": "save", "settings": {"x": "y" * 40000}}):
            self.assertEqual(self.alerts_post(bad)[0], 400, bad)
        self.assertEqual(self.alerts_post({"action": "test"}, requested=False)[0], 403)
        self.assertEqual(self.alerts_post({"action": "test"}, origin="http://evil.example")[0], 403)
        self.assertFalse(self.alerts_log.exists())
        code, data = self.alerts_post({"action": "save", "settings": {"on": False}})
        self.assertEqual(code, 200, data)
        arguments, request = json.loads(self.alerts_log.read_text())
        self.assertEqual(arguments, ["--web"])
        self.assertEqual(json.loads(request), {"action": "save", "settings": {"on": False}, "actor": "testeradmin"})

    def test_alerts_api_passes_report_email_requests_to_the_helper(self):
        self.alerts_log.unlink(missing_ok=True)
        code, data = self.alerts_post({"action": "reporttest"})
        self.assertEqual(code, 200, data)
        self.assertEqual(json.loads(json.loads(self.alerts_log.read_text())[1])["action"], "reporttest")
        change = {"action": "save", "settings": {"reports": {"on": True, "time": "07:00"}}}
        self.assertEqual(self.alerts_post(change)[0], 200)
        self.assertEqual(json.loads(json.loads(self.alerts_log.read_text())[1])["settings"]["reports"]["on"], True)

    def test_shared_include_is_not_a_page(self):
        self.assertEqual(self.request("/asrplus-common.php")[0], 404)

    # -- not set up ----------------------------------------------------------
    def test_missing_network_says_how_to_set_up(self):
        self.network_path.unlink()
        code, _, data = self.request("/api.php")
        payload = json.loads(data)
        self.assertEqual(code, 200)
        self.assertEqual(payload["setup"], "missing")
        self.assertIn("sudo asrplus create", payload["error"])
        code, _, page = self.request("/index.php")
        self.assertEqual(code, 200)
        self.assertIn("not set up on this node", page)
        self.assertNotIn("asrplus.js", page)

    def test_invalid_network_is_reported_not_crashed(self):
        self.network_path.write_text(json.dumps({"schema": 1, "networkId": "x", "hubs": []}))
        payload = json.loads(self.request("/api.php")[2])
        self.assertEqual(payload["setup"], "invalid")

    # -- status --------------------------------------------------------------
    def test_status_uses_network_file_names_and_order(self):
        code, headers, data = self.request("/api.php")
        self.assertEqual(code, 200, data)
        payload = json.loads(data)
        self.assertEqual(payload["network"], {"name": "Test Network"})
        self.assertEqual([hub["id"] for hub in payload["hubs"]], ["hub-a", "hub-b"])
        self.assertEqual([hub["name"] for hub in payload["hubs"]], ["Hub A", "Hub B"])
        self.assertTrue(payload["hubs"][0]["controller"])
        for hub in payload["hubs"]:
            self.assertNotIn("admissionCapacity", hub)
            self.assertNotIn("capacity", hub)
        self.assertNotIn("telemetry", payload)
        # Version per node, so the dashboard shows which nodes still wait for their update.
        self.assertEqual(payload["asrplusVersion"], "0.2.0")
        self.assertEqual(payload["hubs"][1]["asrplusVersion"], "0.1.0")
        self.assertEqual([t["callsign"] for t in payload["talkers"]], ["N0CALL"])
        self.assertEqual(payload["talkers"][0]["heardOn"], "Hub A")
        revision = headers["X-ASRPlus-Revision"]
        code, _, _ = self.request("/api.php", headers={"X-ASRPlus-Known-Revision": revision})
        self.assertEqual(code, 204)

    def test_stale_or_missing_status_is_unavailable(self):
        self.status_path.write_text(json.dumps(status(int(time.time()) - 60)))
        self.assertEqual(self.request("/api.php")[0], 503)
        self.status_path.unlink()
        code, _, data = self.request("/api.php")
        self.assertEqual(code, 503)
        self.assertIn("not ready", json.loads(data)["error"])

    def test_hub_missing_from_status_shows_unavailable(self):
        snapshot = status()
        snapshot["hubs"] = [hub for hub in snapshot["hubs"] if hub["id"] != "hub-b"]
        self.status_path.write_text(json.dumps(snapshot))
        hubs = json.loads(self.request("/api.php")[2])["hubs"]
        self.assertEqual(hubs[1]["id"], "hub-b")
        self.assertFalse(hubs[1]["available"])

    # -- control -------------------------------------------------------------
    def test_connect_runs_the_helper_with_exact_request(self):
        code, payload = self.post({"hub": "hub-b", "action": "connect", "node": "1999", "permanent": True})
        self.assertEqual(code, 200, payload)
        self.assertEqual(payload["queued"], True)
        self.assertNotIn("extra", payload)
        sent = json.loads(self.request_log.read_text())
        self.assertEqual(sent, {"hub": "hub-b", "action": "connect", "node": "1999",
                                "permanent": True, "actor": "testeradmin"})

    def test_drop_client_by_callsign(self):
        code, _ = self.post({"hub": "hub-a", "action": "drop-client", "node": "N0CALL"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(self.request_log.read_text())["action"], "drop-client")

    def test_bridge_control_passes_only_bounded_fields(self):
        request = {"hub": "hub-b", "action": "bridge-control", "node": "",
                   "operation": "connect", "bridgeId": "ysf_wide",
                   "destination": "12345", "client": "", "bridgeMode": ""}
        self.assertEqual(self.post(request)[0], 403)
        self.assertFalse(self.request_log.exists())
        self.network_path.write_text(json.dumps(network(actions=["bridge-control"])))
        code, _ = self.post({"hub": "hub-b", "action": "bridge-control", "node": "",
                             "operation": "connect", "bridgeId": "ysf_wide",
                             "destination": "12345", "client": "", "bridgeMode": ""})
        self.assertEqual(code, 200)
        sent = json.loads(self.request_log.read_text())
        self.assertEqual(sent, {"hub": "hub-b", "action": "bridge-control", "node": "",
                                "permanent": False, "actor": "testeradmin", "operation": "connect",
                                "bridgeId": "ysf_wide", "destination": "12345", "client": "",
                                "clientId": "", "bridgeMode": ""})

        self.request_log.unlink()
        bad = {"hub": "hub-b", "action": "bridge-control", "node": "",
               "operation": "connect", "bridgeId": "ysf_wide",
               "destination": "12345; reboot", "client": "", "bridgeMode": ""}
        self.assertEqual(self.post(bad)[0], 400)
        self.assertFalse(self.request_log.exists())
        # A DMR client ID rides only on a Kick, and only as a plain number.
        for extra in ({"clientId": "3101234"},
                      {"operation": "kick", "destination": "", "client": "K7ABC", "clientId": "1; reboot"}):
            self.assertEqual(self.post(dict(bad, destination="12345") | extra)[0], 400)
        self.assertFalse(self.request_log.exists())
        code, _ = self.post(dict(bad, operation="kick", destination="", client="K7ABC", clientId="3101234"))
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(self.request_log.read_text())["clientId"], "3101234")

    def test_dashboard_has_capability_discovered_bridge_controls(self):
        script = (WEB / "asrplus.js").read_text()
        self.assertIn("hub.bridgeCards", script)
        self.assertIn("Pending confirmation", script)
        self.assertIn("bridge-control", script)
        self.assertIn("card.destinations", script)
        # Zello action is labelled Kick (no time shown); it never disconnects or bans and is gated on a valid name.
        self.assertIn("kick=element('button','','Kick')", script)
        self.assertIn("does not remove or ban them in Zello", script)

    def test_dashboard_reports_the_nodes_link_receipt(self):
        script = (WEB / "asrplus.js").read_text()
        self.assertIn("watchLinkReceipt", script)
        self.assertIn("not confirmed by the node", script)
        self.assertIn("did not verify and was ignored", script)

    def test_receipt_check_is_read_only_and_validated(self):
        for bad in ({"hub": "hub-a", "action": "link-result", "id": "../x"},
                    {"hub": "hub-a", "action": "link-result", "id": "a" * 32, "node": "1999"},
                    {"hub": "nope", "action": "link-result", "id": "a" * 32},
                    {"hub": "hub-a", "action": "connect", "node": "2000", "id": "a" * 32}):
            code, payload = self.post(bad)
            self.assertEqual(code, 400, bad)
        self.assertFalse(self.request_log.exists())

    def test_cross_site_and_malformed_requests_are_refused(self):
        good = {"hub": "hub-a", "action": "disconnect", "node": "1999"}
        self.assertEqual(self.post(good, origin=False)[0], 403)
        self.assertEqual(self.post(good, requested=False)[0], 403)
        headers = {"Origin": "http://evil.example", "X-ASRPlus-Requested-With": "control"}
        code, _, _ = self.request("/api.php", "admin", "POST", json.dumps(good), headers)
        self.assertEqual(code, 403)
        for bad in (
            good | {"actor": "someone"},
            good | {"receiptAccountId": "1"},
            good | {"action": "ban"},
            good | {"action": "fanout"},
            good | {"hub": "other-hub"},
            good | {"node": "2001"},
            good | {"node": "12"},
            good | {"node": "1999; ls"},
            good | {"permanent": "yes"},
            {"hub": "hub-a", "action": "drop-client", "node": "1999"},
        ):
            code, payload = self.post(bad)
            self.assertIn(code, (400, 403), bad)
            self.assertEqual(payload["outcome"], "rejected", bad)
        self.assertFalse(self.request_log.exists())

    def test_network_file_limits_actions_per_hub(self):
        self.network_path.write_text(json.dumps(network(actions=["connect"], permanentLinks=False)))
        self.assertEqual(self.post({"hub": "hub-b", "action": "disconnect", "node": "2001"})[0], 403)
        self.assertEqual(self.post({"hub": "hub-b", "action": "connect", "node": "1999",
                                    "permanent": True})[0], 403)
        self.assertFalse(self.request_log.exists())
        self.assertEqual(self.post({"hub": "hub-b", "action": "connect", "node": "1999"})[0], 200)
        controls = json.loads(self.request("/api.php")[2])["hubs"][1]["controls"]
        self.assertEqual(controls, {"connect": True, "disconnect": False, "dropClient": False,
                                    "bridgeControl": False, "permanent": False})


if __name__ == "__main__":
    unittest.main()
