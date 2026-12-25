"""ASR Assist on the ASRPlus dashboard: phrase parsing, digits-only numbers, and that it can only act through control()."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
HARNESS = """
const vm=require('vm'),fs=require('fs');
const m={exports:{}};vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'),{module:m,globalThis:{},console});
const a=m.exports;const out={};
for(const t of JSON.parse(process.argv[2])) {out[t]=a.parse(t); out['B:'+t]=a.parseBridge(t); out['N:'+t]=a.parseBan(t); out['S:'+t]=a.parseSchedule(t);}
out.__spoken=a.spokenDigits('Node 641,890 and 2000 and TG 91');
out.__plain=a.plainDigits('Node 641,890');
out.__voice=(a.bestVoice([{name:'eSpeak',lang:'en-US'},{name:'Google UK English Female',lang:'en-GB'},{name:'Google US English',lang:'en-US'}],'')||{}).name;
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AssistPanelTest(unittest.TestCase):
    def run_node(self, phrases):
        result = subprocess.run(["node", "-e", HARNESS, str(WEB / "assist.js"), json.dumps(phrases)],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_phrases_with_and_without_node_and_spoken_digits(self):
        phrases = ["connect to 12345", "Connect to node 12345.", "connect to 1 2 3 4 5", "connect to 12,345",
                   "connect to twelve thousand three hundred forty five", "hang up on 12345",
                   "on hubx connect to 54321", "disconnect 2000 from hubx", "local monitor 2000", "listen to 2000"]
        out = self.run_node(phrases)
        for phrase in phrases[:5]:
            self.assertEqual(out[phrase], {"action": "connect", "node": "12345", "hubText": ""}, phrase)
        self.assertEqual(out["hang up on 12345"]["action"], "disconnect")
        self.assertEqual(out["on hubx connect to 54321"], {"action": "connect", "node": "54321", "hubText": "hubx"})
        self.assertEqual(out["disconnect 2000 from hubx"], {"action": "disconnect", "node": "2000", "hubText": "hubx"})
        self.assertEqual(out["local monitor 2000"]["action"], "local-monitor")
        self.assertEqual(out["listen to 2000"]["action"], "monitor")

    def test_not_a_command_and_bad_numbers(self):
        out = self.run_node(["who is on", "connect to node", "connect to 12"])
        self.assertIsNone(out["who is on"])
        self.assertIn("error", out["connect to node"])
        self.assertIn("error", out["connect to 12"])

    def test_bridge_phrases(self):
        phrases = ["kick W1AW", "kick W1AW from DMR on hubx", "net mode ysf", "net connect to 5 3 4 3 0", "net disconnect",
                   "switch net bridge to dmr", "connect to net bridge 12345", "net connect", "connect to 12345", "who is on"]
        out = self.run_node(phrases)
        self.assertEqual(out["B:kick W1AW"], {"kind": "kick", "who": "W1AW", "bridgeText": "", "hubText": ""})
        self.assertEqual(out["B:kick W1AW from DMR on hubx"], {"kind": "kick", "who": "W1AW", "bridgeText": "DMR", "hubText": "hubx"})
        self.assertEqual(out["B:net mode ysf"]["op"], "mode")
        self.assertEqual(out["B:net connect to 5 3 4 3 0"]["value"], "53430")
        self.assertEqual(out["B:net disconnect"]["op"], "disconnect")
        self.assertEqual(out["B:switch net bridge to dmr"], {"kind": "net", "op": "mode", "value": "dmr", "hubText": ""})
        self.assertEqual(out["B:connect to net bridge 12345"]["value"], "12345")
        self.assertIn("error", out["B:net connect"])
        for plain in ("connect to 12345", "who is on"):
            self.assertIsNone(out["B:" + plain])
        self.assertEqual(out["connect to 12345"]["action"], "connect")  # plain node phrases are unchanged

    def test_ban_and_schedule_phrases(self):
        phrases = ["ban W1AW", "ban w1aw for 1 hour", "ban node 12345", "ban 5 3 4 3 0 for a week", "unban W1AW", "ban w1aw for ever",
                   "list schedules", "pause schedule nightly for 1 hour", "resume the nightly schedule", "disable timer backup.timer on hubx",
                   "enable schedule x", "pause schedule x for 5 years", "connect to 12345", "banana"]
        out = self.run_node(phrases)
        self.assertEqual(out["N:ban W1AW"], {"kind": "ban", "op": "ban", "banKind": "callsign", "value": "W1AW", "duration": "permanent"})
        self.assertEqual(out["N:ban w1aw for 1 hour"]["duration"], "1h")
        self.assertEqual(out["N:ban node 12345"]["banKind"], "node")
        self.assertEqual(out["N:ban 5 3 4 3 0 for a week"]["value"], "53430")
        self.assertEqual(out["N:unban W1AW"]["op"], "unban")
        self.assertIn("error", out["N:ban w1aw for ever"])
        self.assertEqual(out["S:list schedules"]["op"], "list")
        self.assertEqual(out["S:pause schedule nightly for 1 hour"], {"kind": "schedule", "what": "schedule", "name": "nightly", "op": "pause-60", "hubText": ""})
        self.assertEqual(out["S:resume the nightly schedule"]["op"], "resume")
        self.assertEqual(out["S:disable timer backup.timer on hubx"], {"kind": "schedule", "what": "timer", "name": "backup.timer", "op": "disable", "hubText": "hubx"})
        self.assertIn("error", out["S:enable schedule x"])
        self.assertIn("error", out["S:pause schedule x for 5 years"])
        for plain in ("connect to 12345", "banana"):
            self.assertIsNone(out["N:" + plain]); self.assertIsNone(out["S:" + plain]); self.assertIsNone(out["B:" + plain])

    def test_digits_only_and_voice_choice(self):
        out = self.run_node([])
        self.assertEqual(out["__plain"], "Node 641890")
        self.assertEqual(out["__spoken"], "Node six four one eight nine zero and two zero zero zero and TG nine one")
        self.assertEqual(out["__voice"], "Google U" + "K English Female")

    def test_it_never_calls_the_network_itself_and_is_wired_in(self):
        source = (WEB / "assist.js").read_text()
        self.assertNotIn("fetch(", source)  # actions go only through the dashboard's control()
        self.assertIn("ctx.control(", source)
        self.assertIn("ctx.bridgeControl(", source)
        self.assertIn("ctx.bansCall(", source)
        self.assertIn("ctx.schedCall(", source)  # bridge phrases use the same signed path as the buttons
        self.assertIn("assist.js", (WEB / "index.php").read_text())
        self.assertIn("asrplusAssistInit", (WEB / "asrplus.js").read_text())


if __name__ == "__main__":
    unittest.main()
