#!/usr/bin/env python3
import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime,timezone,timedelta
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("notify", Path(__file__).with_name("asr-beacon-update-notify.py"))
n = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(n)


class Relay:
    sent = []
    def __init__(self, host, port, timeout): self.address = (host, port, timeout)
    def __enter__(self): return self
    def __exit__(self, *_): return False
    def send_message(self, message): self.sent.append(message); return {}


class Tests(unittest.TestCase):
    def setUp(self): Relay.sent.clear()

    def test_outcome_mapping_and_sanitized_mail(self):
        now=datetime.now(timezone.utc)
        for status in n.EVENTS:
            self.assertEqual(n.notify({"schema":1,"status":status,"sha256":"a"*64,
                                       "checked_at":now.isoformat()},
                                      "operator@example.org", Relay,now), "accepted")
        self.assertEqual(len(Relay.sent), len(n.EVENTS))
        self.assertTrue(all("a"*64 not in message.get_content() for message in Relay.sent))
        self.assertEqual(n.notify({"schema":1,"status":"current","checked_at":now.isoformat()}, "operator@example.org", Relay,now),
                         "no-notification")

    def test_missing_stale_or_incomplete_input_refused(self):
        now=datetime.now(timezone.utc)
        for row in ({}, {"schema":1}, {"schema":1,"status":"updated","sha256":"bad","checked_at":now.isoformat()},
                    {"schema":2,"status":"updated","checked_at":now.isoformat()},
                    {"schema":1,"status":"updated","checked_at":(now-timedelta(hours=1)).isoformat()}):
            self.assertIsNone(n.event(row,now))
        for recipient in ("", "not-an-address", "a@example.org\nBcc:x@example.org"):
            with self.assertRaises(ValueError):
                n.notify({"schema":1,"status":"updated","checked_at":now.isoformat()}, recipient, Relay,now)

    def test_secure_file_contract_and_main(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); result=root/"result"; recipient=root/"recipient"
            result.write_text(json.dumps({"schema":1,"status":"updated","checked_at":datetime.now(timezone.utc).isoformat()}));result.chmod(0o600)
            recipient.write_text("operator@example.org\n");recipient.chmod(0o600)
            with patch.object(n,"RESULT",result),patch.object(n,"RECIPIENT",recipient), \
                 patch.object(n,"secure_text",side_effect=[result.read_text(),recipient.read_text().strip()]), \
                 patch.object(n,"invocation_record",side_effect=lambda record,env:record), \
                 patch.object(n,"notify",return_value="accepted"):
                self.assertEqual(n.main(),0)
            self.assertIn('"updated"',n.secure_text(result,owner=os.getuid()))
            result.chmod(0o644)
            with self.assertRaises(ValueError): n.secure_text(result,owner=os.getuid())
            self.assertIn('"updated"',n.secure_text(result,owner=os.getuid(),allowed_modes=(0o600,0o644)))
            for mode in (0o666,0o640,0o444):
                result.chmod(mode)
                with self.assertRaises(ValueError): n.secure_text(result,owner=os.getuid(),allowed_modes=(0o600,0o644))

    def test_invocation_binding(self):
        now=datetime.now(timezone.utc)
        invocation="a"*32
        env={"MONITOR_UNIT":n.UNIT,"MONITOR_INVOCATION_ID":invocation,
             "MONITOR_SERVICE_RESULT":"success"}
        record={"schema":1,"status":"updated","checked_at":now.isoformat(),
                "invocation_id":invocation}
        self.assertEqual(n.invocation_record(record,env,now),record)
        old=dict(record,invocation_id="b"*32)
        with self.assertRaises(ValueError):n.invocation_record(old,env,now)
        failed=dict(env,MONITOR_SERVICE_RESULT="timeout")
        for row in (old,record,None):
            self.assertEqual(n.invocation_record(row,failed,now)["status"],"invocation_failed")
        refusal=dict(record,status="checksum_failed")
        self.assertEqual(n.invocation_record(refusal,failed,now),refusal)
        with self.assertRaises(ValueError):n.invocation_record(refusal,env,now)
        self.assertIsNone(n.event(dict(record,status=[]),now))
        with self.assertRaises(ValueError):n.invocation_record(record,{},now)


if __name__ == "__main__": unittest.main()
