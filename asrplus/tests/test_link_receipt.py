#!/usr/bin/env python3
"""Link receipts end to end, offline: queue -> member acknowledgment -> receipt.

Run: python3 asrplus/tests/test_link_receipt.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))

import test_network_control as control_tests  # noqa: E402
import test_remote_endpoint as endpoint_tests  # noqa: E402
import asrplus_link_receipt  # noqa: E402
from asrplus_command_integrity import sign_acknowledgment  # noqa: E402


class ReceiptTests(endpoint_tests.EndpointTests):
    """Reuses the endpoint fixture (hub-b key is KEY); reads with the control helper."""

    def setUp(self):
        super().setUp()
        self.control = control_tests.load_control()
        self.control.load_network = lambda: endpoint_tests.asrplus_network.parse(endpoint_tests.NETWORK)
        self.control.RESULT_ROOT = self.endpoint.RESULT_ROOT
        self.control.QUEUE_ROOT = self.endpoint.QUEUE_ROOT
        self.control.INTEGRITY_CONFIG = self.endpoint.INTEGRITY_CONFIG
        self.control.AUDIT_PATH = self.base / "audit.jsonl"

    def receipt(self, command):
        import io
        from contextlib import redirect_stdout
        sys.stdin = io.StringIO(json.dumps({"hub": "hub-b", "action": "link-result", "id": command["id"]}))
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.control.main()
        return code, json.loads(out.getvalue().strip().splitlines()[-1])

    def acknowledged(self, result, action="connect"):
        command = self.enqueue("hub-b", "1998", action)
        self.call("hub-b", "asrplus-poll")
        ack = sign_acknowledgment(result, command, endpoint_tests.KEY, "hub-b-k1")
        code, response = self.call("hub-b", f"asrplus-ack {command['id']}", ack)
        self.assertEqual((code, response), (0, {"ok": True}))
        return command

    def result_path(self, command):
        return self.endpoint.RESULT_ROOT / "hub-b" / f"{command['id']}.json"

    def test_success_receipt_is_confirmed(self):
        command = self.acknowledged({"ok": True, "exitCode": 0, "message": "Native command returned."})
        code, response = self.receipt(command)
        self.assertEqual((code, response["state"]), (0, "confirmed"))

    def test_failure_receipt_reports_the_node_failure(self):
        command = self.acknowledged({"ok": False, "exitCode": 2, "message": "Asterisk rejected the command."})
        code, response = self.receipt(command)
        self.assertEqual((code, response["state"]), (0, "failed"))
        self.assertIn("rejected", response["message"])

    def test_uncertain_receipt_is_not_called_success_or_failure(self):
        command = self.acknowledged({"ok": False, "exitCode": 75, "message": "uncertain"})
        self.assertEqual(self.receipt(command)[1]["state"], "uncertain")

    def test_tampered_receipt_is_refused(self):
        command = self.acknowledged({"ok": False, "exitCode": 2, "message": "Asterisk rejected the command."})
        path = self.result_path(command)
        record = json.loads(path.read_text())
        record["remoteResult"]["ok"] = True  # someone flips the result on disk
        path.write_text(json.dumps(record))
        self.assertEqual(self.receipt(command)[1]["state"], "refused")

    def test_receipt_copied_from_another_command_is_refused(self):
        first = self.acknowledged({"ok": True, "exitCode": 0, "message": "ok"})
        second = self.enqueue("hub-b", "1998", "disconnect")
        record = json.loads(self.result_path(first).read_text())
        self.result_path(second).write_text(json.dumps(record))
        self.assertEqual(self.receipt(second)[1]["state"], "refused")

    def test_stripped_seal_is_never_confirmed(self):
        command = self.acknowledged({"ok": True, "exitCode": 0, "message": "ok"})
        path = self.result_path(command)
        record = json.loads(path.read_text())
        del record["receiptSeal"]
        path.write_text(json.dumps(record))
        self.assertEqual(self.receipt(command)[1]["state"], "not-confirmed")

    def test_missing_receipt_waits_then_times_out_as_not_confirmed(self):
        command = self.enqueue("hub-b", "1998")
        self.assertEqual(self.receipt(command)[1]["state"], "pending")
        key = endpoint_tests.KEY
        late = command["expiresEpoch"] + asrplus_link_receipt.GRACE_SECONDS + 1
        state = asrplus_link_receipt.evaluate("hub-b", "1998", command["id"], self.endpoint.RESULT_ROOT,
                                              self.endpoint.QUEUE_ROOT, key, now=late)
        self.assertEqual(state["state"], "not-confirmed")
        # A command that is gone and never answered is also not confirmed, never success.
        self.result_path(command).parent.mkdir(parents=True, exist_ok=True)
        (self.endpoint.QUEUE_ROOT / "hub-b" / f"{command['id']}.json").unlink()
        self.assertEqual(self.receipt(command)[1]["state"], "not-confirmed")

    def test_bad_id_and_controller_are_refused(self):
        import io
        from contextlib import redirect_stdout
        for request in ({"hub": "hub-b", "action": "link-result", "id": "../etc"},
                        {"hub": "hub-a", "action": "link-result", "id": "a" * 32}):
            sys.stdin = io.StringIO(json.dumps(request))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(self.control.main(), 1)

    # Inherited endpoint tests are not repeated here.
    for _name in [n for n in dir(endpoint_tests.EndpointTests) if n.startswith("test_")]:
        locals()[_name] = None
    del _name


if __name__ == "__main__":
    unittest.main()
