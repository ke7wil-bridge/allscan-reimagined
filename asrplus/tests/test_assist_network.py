#!/usr/bin/env python3
"""ASR Assist, the network part: which node a phrase means, which node connects, and commands for every node.

Runs web/assist-network.js with web/assist.js in node. Documentation node numbers only.
Run: python3 asrplus/tests/test_assist_network.py
"""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
HARNESS = """
const vm=require('vm'),fs=require('fs');
const load=f=>{const m={exports:{}};vm.runInNewContext(fs.readFileSync(f,'utf8'),{module:m,globalThis:{},console});return m.exports};
const a=load(process.argv[1]),n=load(process.argv[2]);
const {hubs,selected,off,talkers,phrases}=JSON.parse(process.argv[3]);
const sel=hubs.find(h=>h.id===selected)||null;
const out={};
for(const p of phrases){
  const told=n.answer(p,hubs,talkers||[],sel,a.speechNumber);
  if(told){out[p]={told};continue}
  const c=n.understand(p,hubs,a.speechNumber);
  if(!c||c.error){out[p]=c;continue}
  const r=n.plan(c,hubs,sel,(h,x)=>(off||[]).includes(h.id)?'off:'+h.id:'');
  out[p]={steps:r.steps.map(s=>[s.hub.id,s.action,s.node,s.mode].filter(Boolean).join(' ')),notes:r.notes,many:r.many,error:r.error};
}
for(const p of phrases){const w=n.takeWhere(p,hubs,a.speechNumber);out['W:'+p]=[w.text,w.where?(w.where.all?'all':w.where.set?w.where.set.map(h=>h.id):w.where.hub.id):null]}
console.log(JSON.stringify(out));
"""


def hub(hub_id, node, name, connections=(), **extra):
    return {"id": hub_id, "node": node, "name": name, "available": True, "stale": False,
            "connections": [c if isinstance(c, dict) else {"node": c, "label": c, "mode": "Transceive"} for c in connections]} | extra


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AssistNetwork(unittest.TestCase):
    def setUp(self):
        self.hubs = [hub("main", "2001", "Main Hub", controller=True), hub("d12", "2002", "d12"), hub("hub2", "2003", "Hub Two")]

    def run_all(self, *phrases, **extra):
        result = subprocess.run(["node", "-e", HARNESS, str(WEB / "assist.js"), str(WEB / "assist-network.js"),
                                 json.dumps({"hubs": self.hubs, "selected": "main", "phrases": phrases} | extra)],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def steps(self, expected, **extra):
        out = self.run_all(*expected, **extra)
        for phrase, want in expected.items():
            self.assertIsNotNone(out[phrase], phrase)
            self.assertEqual(out[phrase].get("steps"), want, f"{phrase}: {out[phrase]}")
        return out

    def test_private_nodes_that_list_each_other_do_not_loop(self):
        self.hubs = [hub("main", "1999", "Main Hub", ["1998"], controller=True), hub("d12", "1998", "d12", ["1999"]), hub("hub2", "1997", "Hub Two", ["1996"])]
        self.steps({"connect all nodes to 54321": ["main connect 54321", "hub2 connect 54321"]})

    def test_links_still_being_tried(self):
        self.hubs[1]["pendingConnections"] = [{"node": "54321", "label": "54321", "nativeState": "connecting"}]
        out = self.steps({"connect all nodes to 54321": ["main connect 54321", "hub2 connect 54321"],
                          "disconnect 54321 from all nodes": ["d12 disconnect 54321"]})
        self.assertEqual(out["connect all nodes to 54321"]["notes"], ["d12 is already trying to reach 54321."])
        told = self.run_all("who is connected to d12")["who is connected to d12"]["told"]
        self.assertEqual(told, "d12 has no connections. d12 is still trying to reach 54321.")

    def test_one_node_and_which_node_connects(self):
        self.steps({phrase: ["d12 connect 54321"] for phrase in (
            "connect 54321 using d12", "connect to node 54321 using node d12", "connect using d12 to 54321",
            "using d12 connect to 54321", "use d12 to connect to 54321", "Please connect 54,321 via 2002.",
            "on d12, connect to 5 4 3 2 1", "tell d12 to connect to 54321", "d12 connect to 54321",
            "connect 54321 on d12", "connect node d12 to 54321", "connect 54321 to d12", "link d12 with 54321",
            "connect 54321 through node 2 0 0 2", "connect to 54321 from d12")})
        self.steps({"connect 54321": ["main connect 54321"], "connect 54321 on this node": ["main connect 54321"],
                    "monitor 54321 using hub 2": ["hub2 connect 54321 monitor"],
                    "local monitor 54321 on the hub two hub": ["hub2 connect 54321 local-monitor"],
                    "listen to 54321 on main": ["main connect 54321 monitor"],
                    "connect hub two to 54321": ["hub2 connect 54321"], "connect hub two to five four three two one": ["hub2 connect 54321"],
                    "connect to five four to three one": ["main connect 54231"], "monitor hub two on d12": ["d12 connect 2003 monitor"],
                    "connect d12 to hub two": ["d12 connect 2003"], "connect master to d12": ["main connect 2002"]})

    def test_connect_a_to_b_using_c(self):
        want = ["d12 connect 12345", "d12 connect 54321"]
        out = self.steps({"connect node 12345 to 54321 using node d12": want, "using d12, connect 12345 to 54321": want,
                          "connect 12345 and 54321 on d12": want, "connect 12345 to 54321 together via d12": want})
        self.assertFalse(out["connect node 12345 to 54321 using node d12"]["many"])
        self.steps({"connect main to 54321 using d12": ["d12 connect 2001", "d12 connect 54321"],
                    "connect d12 to 54321 using d12": ["d12 connect 54321"]})
        # Links that are there, or would make a loop, are not made again.
        self.hubs[1]["connections"] = [{"node": "2001", "mode": "Transceive"}]
        self.steps({"connect main to 54321 using d12": ["d12 connect 54321"]})
        self.hubs[0]["connections"] = [{"node": "54321", "mode": "Transceive"}]
        self.steps({"connect main to 54321 using d12": []})

    def test_neither_node_is_ours_asks_for_one(self):
        out = self.run_all("connect 12345 to 54321", "connect 12345 using 54321", "connect 12345 using nowhere",
                           "connect nowhere to 12345", "connect 12345 using hub", "connect main to main", "connect main")
        self.assertIn('Add "using', out["connect 12345 to 54321"]["error"])
        self.assertIn("not part of this network", out["connect 12345 using 54321"]["error"])
        self.assertIn('"nowhere"', out["connect 12345 using nowhere"]["error"])
        self.assertIn('"nowhere"', out["connect nowhere to 12345"]["error"])
        self.assertIn("more than one node (Main Hub, Hub Two)", out["connect 12345 using hub"]["error"])
        self.assertIn("same node", out["connect main to main"]["error"])
        self.assertIn("itself", out["connect main"]["error"])

    def test_every_node_to_one_place(self):
        want = ["main connect 54321", "d12 connect 54321", "hub2 connect 54321"]
        out = self.steps({phrase: want for phrase in (
            "connect all nodes to 54321", "connect 54321 on all nodes", "connect every node to 54321",
            "connect 54321 everywhere", "connect all to 54321", "connect all of my hubs to 54321",
            "connect 54321 using all nodes", "on all nodes connect to 54321")})
        self.assertTrue(out["connect 54321 everywhere"]["many"])
        self.steps({"connect d12 and hub two to 54321": want[1:], "connect 54321 using d12 and hub two": want[1:]})
        # Nodes already linked together need only one link out; more would make a loop.
        self.hubs[1]["connections"] = [{"node": "2001", "mode": "Transceive"}]
        out = self.steps({"connect all nodes to 54321": [want[0], want[2]],
                          "local monitor 54321 on all nodes": [w + " local-monitor" for w in want]})
        self.assertIn("d12 reaches 54321", out["connect all nodes to 54321"]["notes"][0])
        # The same private number on two nodes is not a shared link.
        self.hubs[1]["connections"] = [{"node": "1999", "mode": "Transceive"}]
        self.hubs[0]["connections"] = [{"node": "1999", "mode": "Transceive"}]
        self.steps({"connect all nodes to 54321": want})
        self.hubs[2]["stale"] = True
        out = self.steps({"connect all nodes to 54321": want[:2]})
        self.assertIn("Hub Two is not reporting", " ".join(out["connect all nodes to 54321"]["notes"]))

    def test_one_node_to_every_other(self):
        self.steps({"connect to all nodes": ["main connect 2002", "main connect 2003"],
                    "connect d12 to all other nodes": ["d12 connect 2001", "d12 connect 2003"],
                    "connect all nodes together": ["main connect 2002", "main connect 2003"],
                    "connect all nodes to each other": ["main connect 2002", "main connect 2003"],
                    "connect all nodes together using d12": ["d12 connect 2001", "d12 connect 2003"],
                    "connect all nodes to 54321 using d12": ["d12 connect 2001", "d12 connect 2003", "d12 connect 54321"],
                    "connect d12 and hub two": ["d12 connect 2003"]})
        self.hubs[2]["connections"] = [{"node": "2001", "mode": "Transceive"}]
        out = self.steps({"connect to all nodes": ["main connect 2002"]})
        self.assertIn("Hub Two is already linked with Main Hub.", out["connect to all nodes"]["notes"])

    def test_disconnect(self):
        self.hubs[0]["connections"] = [{"node": "54321"}]
        self.hubs[2]["connections"] = [{"node": "54321"}]
        out = self.steps({"disconnect 54321 from all nodes": ["main disconnect 54321", "hub2 disconnect 54321"],
                          "drop 54321 everywhere": ["main disconnect 54321", "hub2 disconnect 54321"],
                          "disconnect 54321 from hub two": ["hub2 disconnect 54321"], "drop 54321 using d12": ["d12 disconnect 54321"],
                          "hang up on 54321": ["main disconnect 54321"], "disconnect d12 from 54321": ["d12 disconnect 54321"],
                          "disconnect 12345 from d12": ["d12 disconnect 12345"], "disconnect d12 from main": ["main disconnect 2002"]})
        self.assertTrue(out["drop 54321 everywhere"]["many"])
        out = self.run_all("disconnect 12345 from all nodes", "disconnect all nodes", "disconnect everything")
        self.assertIn("None of those nodes", out["disconnect 12345 from all nodes"]["error"])
        self.assertIn("never drop every link", out["disconnect all nodes"]["error"])
        self.assertFalse((out["disconnect everything"] or {}).get("steps"))

    def test_a_node_with_the_control_off_is_named_and_skipped(self):
        out = self.steps({"connect all nodes to 54321": ["main connect 54321", "hub2 connect 54321"],
                          "connect 54321 using d12": []}, off=["d12"])
        self.assertEqual(out["connect 54321 using d12"]["notes"], ["off:d12"])
        self.steps({"connect d12 to hub two": ["hub2 connect 2002"]}, off=["d12"])  # the other end can make the link

    def test_nothing_selected(self):
        out = self.run_all("connect 54321", "connect 54321 using d12", "disconnect 54321 on this node", selected="")
        self.assertIn('Add "using', out["connect 54321"]["error"])
        self.assertEqual(out["connect 54321 using d12"]["steps"], ["d12 connect 54321"])
        self.assertIn("Command Center", out["disconnect 54321 on this node"]["error"])

    def test_not_a_node_phrase(self):
        out = self.run_all("what is the weather", "connect to node", "kick W1AW", "ban W1AW", "list schedules", "tell me a story")
        for phrase in ("what is the weather", "connect to node", "kick W1AW", "ban W1AW", "list schedules", "tell me a story"):
            self.assertFalse((out[phrase] or {}).get("steps"), phrase)
            self.assertNotIn("told", out[phrase] or {}, phrase)

    def test_where_a_bridge_phrase_acts(self):
        out = self.run_all("kick W1AW from DMR on hub two", "kick W1AW from all nodes", "net disconnect everywhere",
                           "kick W1AW from DMR", "net connect to 12345", "kick W1AW using d12", "kick W1AW from main")
        self.assertEqual(out["W:kick W1AW from DMR on hub two"], ["kick W1AW from DMR", "hub2"])
        self.assertEqual(out["W:kick W1AW from all nodes"], ["kick W1AW", "all"])
        self.assertEqual(out["W:net disconnect everywhere"], ["net disconnect", "all"])
        self.assertEqual(out["W:kick W1AW from DMR"], ["kick W1AW from DMR", None])
        self.assertEqual(out["W:net connect to 12345"], ["net connect to 12345", None])
        self.assertEqual(out["W:kick W1AW using d12"], ["kick W1AW", "d12"])
        self.assertEqual(out["W:kick W1AW from main"], ["kick W1AW", "main"])

    def test_questions_are_answered_from_live_status(self):
        self.hubs[1]["connections"] = [{"node": "54321", "label": "W1AW Newington", "mode": "Transceive"}]
        self.hubs[2].update(available=False)
        talkers = [{"current": True, "callsign": "N0CALL", "heardOn": "d12"}, {"current": False, "callsign": "N0OLD"}]
        out = self.run_all("who is connected to d12", "what is d12 connected to", "who is connected", "is 54321 connected",
                           "where is w1aw", "is 54321 connected to main", "who is talking", "network status", "which nodes are offline",
                           "where is node 99999", "who's on hub two", "help", talkers=talkers)
        told = {phrase: value["told"] for phrase, value in out.items() if not phrase.startswith("W:")}
        self.assertEqual(told["who is connected to d12"], "d12 has 1 connection: W1AW Newington (54321).")
        self.assertEqual(told["what is d12 connected to"], told["who is connected to d12"])
        self.assertIn("Main Hub has no connections.", told["who is connected"])
        self.assertEqual(told["is 54321 connected"], "54321 is connected to d12.")
        self.assertEqual(told["where is w1aw"], "W1AW is connected to d12.")
        self.assertIn("do not see 54321 connected to Main Hub", told["is 54321 connected to main"])
        self.assertEqual(told["who is talking"], "Talking now: N0CALL on d12.")
        self.assertIn("2 of 3 nodes are online", told["network status"])
        self.assertIn("Not reporting: Hub Two", told["which nodes are offline"])
        self.assertIn("do not see 99999", told["where is node 99999"])
        self.assertEqual(told["who's on hub two"], "Hub Two is not reporting.")
        self.assertIn("using Main Hub", told["help"])

    def test_it_only_plans(self):
        source = (WEB / "assist-network.js").read_text()
        for word in ("fetch(", "XMLHttpRequest", "document.", "localStorage"):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
