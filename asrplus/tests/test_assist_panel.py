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
for(const t of JSON.parse(process.argv[2])) out[t]=a.parse(t);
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
        phrases = ["connect to 53430", "Connect to node 53430.", "connect to 5 3 4 3 0", "connect to 53,430",
                   "connect to fifty three thousand four hundred thirty", "hang up on 53430",
                   "on ky2 connect to 674982", "disconnect 2000 from ky2", "local monitor 2000", "listen to 2000"]
        out = self.run_node(phrases)
        for phrase in phrases[:5]:
            self.assertEqual(out[phrase], {"action": "connect", "node": "53430", "hubText": ""}, phrase)
        self.assertEqual(out["hang up on 53430"]["action"], "disconnect")
        self.assertEqual(out["on ky2 connect to 674982"], {"action": "connect", "node": "674982", "hubText": "ky2"})
        self.assertEqual(out["disconnect 2000 from ky2"], {"action": "disconnect", "node": "2000", "hubText": "ky2"})
        self.assertEqual(out["local monitor 2000"]["action"], "local-monitor")
        self.assertEqual(out["listen to 2000"]["action"], "monitor")

    def test_not_a_command_and_bad_numbers(self):
        out = self.run_node(["who is on", "connect to node", "connect to 12"])
        self.assertIsNone(out["who is on"])
        self.assertIn("error", out["connect to node"])
        self.assertIn("error", out["connect to 12"])

    def test_digits_only_and_voice_choice(self):
        out = self.run_node([])
        self.assertEqual(out["__plain"], "Node 641890")
        self.assertEqual(out["__spoken"], "Node six four one eight nine zero and two zero zero zero and TG nine one")
        self.assertEqual(out["__voice"], "Google UK English Female")

    def test_it_never_calls_the_network_itself_and_is_wired_in(self):
        source = (WEB / "assist.js").read_text()
        self.assertNotIn("fetch(", source)  # actions go only through the dashboard's control()
        self.assertIn("ctx.control(", source)
        self.assertIn("assist.js", (WEB / "index.php").read_text())
        self.assertIn("asrplusAssistInit", (WEB / "asrplus.js").read_text())


if __name__ == "__main__":
    unittest.main()
