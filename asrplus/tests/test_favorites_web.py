"""Offline HTTP auth and request framing for Shared Favorites."""
import http.client
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from web_test_server import PHP, WebServerMixin


@unittest.skipUnless(PHP, "php is not installed")
class FavoritesWebTests(WebServerMixin, unittest.TestCase):
    @classmethod
    def extra_env(cls):
        helper = cls.tmp / "helper"
        helper.write_text("#!/usr/bin/env python3\nimport json,sys\nassert sys.argv == [sys.argv[0], '--web']\nreq = json.load(sys.stdin)\nprint(json.dumps({'ok': True, 'request': req, 'selectionsObject': isinstance(req.get('selections'),dict)}))\n")
        helper.chmod(0o700)
        return {"ASRPLUS_FAVORITES_HELPER": str(helper), "ASRPLUS_CONTROL_NO_SUDO": "1"}

    def post(self, body, user="admin", origin=True, requested=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"}
        if user:
            headers["Cookie"] = f"stub_user={user}"
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        if requested:
            headers["X-ASRPlus-Requested-With"] = "control"
        conn.request("POST", "/favorites/api.php", json.dumps(body), headers)
        response = conn.getresponse()
        data = json.loads(response.read())
        conn.close()
        return response.status, data

    def test_auth_and_origin(self):
        self.assertEqual(self.request("/favorites/api.php", None)[0], 403)
        self.assertEqual(self.post({"action":"toggle","on":True}, user=None)[0], 403)
        self.assertEqual(self.post({"action":"toggle","on":True}, origin=False)[0], 403)
        self.assertEqual(self.post({"action":"toggle","on":True}, requested=False)[0], 403)
        self.assertEqual(self.post({"action":"toggle","on":True,"unknown":1})[0], 400)
        self.assertEqual(self.post({"action":"toggle","on":True})[1]["request"], {"action":"toggle","on":True})

    def test_merge_selection_maps_survive_php(self):
        body = {"action":"resolve","hub":"hub-b","token":"x","choice":"merge","order":"master","selections":{}}
        for selection in ({}, {"12345":"member"}):
            body["selections"] = selection
            answer = self.post(body)[1]
            self.assertTrue(answer["selectionsObject"])
            if selection:
                self.assertEqual(answer["request"], body)
        body["selections"] = []
        self.assertEqual(self.post(body)[0], 400)

    def test_page_has_controls_and_no_unauthenticated_data(self):
        status, page = self.request("/favorites/")
        self.assertEqual(status, 200)
        self.assertIn('id="share-on"', page)
        self.assertIn('src="../favorites/favorites.js', page)
        status, page = self.request("/favorites/", None)
        self.assertEqual(status, 403)
        self.assertNotIn('id="share-on"', page)


if __name__ == "__main__":
    unittest.main()
